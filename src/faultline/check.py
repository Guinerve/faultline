"""Exhaustive protection checks with counterexamples.

For every operating mode, every active setting group (the intended one and
every mismatched one), both cases (max and min), every fault-study bus and
every fault type, the checker solves the fault and applies three rules:

``selectivity``
    For each adjacent pair of devices on a path from a source to the fault,
    the downstream device must clear before the upstream device can trip:
    ``down.t_max + selectivity_margin_s <= up.t_min``. If the upstream device
    cannot trip at its current, the pair passes. If the downstream device might
    never trip but the upstream one can, the pair fails. A pair is skipped when
    opening either device leaves the source supplying the same load buses (for
    example two breakers in series on a BESS feed). If the overlap lies where
    the upstream device can trip faster than ``instantaneous_zone_s`` (0.1 s),
    curves cannot decide; the failure has severity ``unproven`` and needs a
    maker's selectivity table.

``sensitivity`` (min case only)
    On each path that carries current from a source to the fault, at least one
    device must clear within ``max_clearing_time_s`` (``t_max`` at the min-case
    current), or the source itself must shut down within that time (an
    inverter overload trip). In the second case the source-survival rule
    reports the consequence. A fault whose total current is below
    ``min_current_a`` fails.

``source_survival`` (both cases)
    An inverter with an overload trip curve must survive until the fault is
    isolated from it: ``t_isolate + survival_margin_s <= t_survive``. Here
    ``t_isolate`` is the smallest ``t_max`` of the devices on its path whose
    opening leaves the inverter connected to a load bus. If no such device
    exists the inverter would be lost with the faulted section anyway, and the
    rule does not apply.

Selectivity is also checked at fault currents between the two cases
(``case: between``), by log-interpolating each device's current between its
min- and max-case values, because an overlap can sit inside that range (for
example in an MCB's magnetic band).

Each failure is a :class:`Counterexample` with a witness: currents, trip-time
intervals, mode, setting group and the rule it broke. Identical failures under
several setting groups are merged into one counterexample that lists them.

Radial and meshed modes
-----------------------

In a radial mode each source has one path to the fault, found by a search of
the topology. This is the v0.1 behaviour and it is unchanged.

A schema 0.2 network may also have meshed modes (rings, zonal buses with
bus-ties, dual-fed load centres). There the checker uses the solver's branch
currents. Each branch that carries at least ``min_current_a`` gets the
direction in which fault current flows through it. The fault paths are the
simple paths from each source bus to the faulted bus along those directions,
so a fault fed from both sides of a ring has two or more paths. On every path
the rules are the same as above. A pair matters when opening the upstream
device would leave the source supplying fewer load buses (with the faulted
bus removed) than opening the downstream device. For source survival the
fault is isolated from an inverter only when every one of its paths is open.

Directional elements
--------------------

A trip unit with ``directional: forward`` trips only when fault current flows
from its bus into its branch; ``reverse`` is the opposite. The direction comes
from the solver: the device's phase currents are projected onto the fault
current, phase by phase. This is an ideal polarising quantity, not a model of
a relay's voltage polarisation or memory. A device whose angle falls within
``direction_margin_deg`` of 90 degrees has direction ``unknown``: it may trip
(``t_min`` from its curve) but is not sure to (``t_max`` infinite). A device
that is blocked by its direction is dropped from the path, because it does
not take part in clearing that fault. Radial modes use the same rule, which
is a no-op for schema 0.1 files (they have no directional devices).

Schema 0.1 files keep the v0.1 behaviour: the checker rejects a mode with a
closed loop. Sequential tripping (current redistribution after the first
device opens) is not modelled in either case.
"""

from __future__ import annotations

import itertools
import json
import math
from collections import deque
from dataclasses import asdict, dataclass, field

from . import __version__
from .devices import Curve, Interval, curve_for
from .fault import FaultResult, FaultSolver, TerminalCurrent
from .model import InverterSource, ModelError, Network, TripUnit

__all__ = [
    "SEVERITY_ORDER",
    "Counterexample",
    "DeviceWitness",
    "ModeSummary",
    "Report",
    "SourceWitness",
    "check_network",
    "passing_modes",
]

SEVERITY_ORDER = {
    "supply lost": 0, "uncleared": 1, "non-selective": 2, "source lost": 3, "unproven": 4,
}


def _num(x: float) -> float | None:
    """JSON-safe number: infinity becomes null."""
    if x is None or not math.isfinite(x):
        return None
    return round(float(x), 4)


@dataclass(frozen=True)
class DeviceWitness:
    id: str
    kind: str
    group: str | None
    current_a: float
    residual_a: float
    t_min: float
    t_max: float

    def to_dict(self) -> dict:
        return {
            "id": self.id, "kind": self.kind, "group": self.group,
            "current_a": _num(self.current_a), "residual_a": _num(self.residual_a),
            "t_min_s": _num(self.t_min), "t_max_s": _num(self.t_max),
        }


@dataclass(frozen=True)
class SourceWitness:
    id: str
    current_a: float
    limit_a: float | None
    demand_a: float | None
    saturated: bool
    survival_s: float
    other_sources_remain: bool

    def to_dict(self) -> dict:
        return {
            "id": self.id, "current_a": _num(self.current_a), "limit_a": _num(self.limit_a),
            "demand_a": _num(self.demand_a), "saturated": self.saturated,
            "survival_s": _num(self.survival_s),
            "other_sources_remain": self.other_sources_remain,
        }


@dataclass
class Counterexample:
    """One rule failure with its witness."""

    rule: str
    severity: str
    mode: str
    case: str
    bus: str
    fault_type: str
    groups: list[str | None]
    intended_group: str | None
    fault_current_a: float
    devices: list[DeviceWitness]
    source: SourceWitness | None
    requirement: str
    shortfall_s: float
    message: str

    @property
    def mismatch(self) -> bool:
        """True if this failure occurs only with a setting group other than the intended one."""
        if self.intended_group is None:
            return False
        return self.intended_group not in self.groups

    def to_dict(self) -> dict:
        return {
            "rule": self.rule, "severity": self.severity, "mode": self.mode, "case": self.case,
            "bus": self.bus, "fault_type": self.fault_type, "groups": self.groups,
            "intended_group": self.intended_group, "mismatch": self.mismatch,
            "fault_current_a": _num(self.fault_current_a),
            "devices": [d.to_dict() for d in self.devices],
            "source": self.source.to_dict() if self.source else None,
            "requirement": self.requirement, "shortfall_s": _num(self.shortfall_s),
            "message": self.message,
        }


@dataclass
class ModeSummary:
    id: str
    intended_group: str | None
    groups_checked: list[str | None]
    faults_solved: int = 0
    design_failures: int = 0
    mismatch_failures: int = 0

    @property
    def passes(self) -> bool:
        return self.design_failures == 0

    @property
    def passes_all_groups(self) -> bool:
        return self.design_failures == 0 and self.mismatch_failures == 0


@dataclass
class Report:
    """Result of :func:`check_network`."""

    network: str
    counterexamples: list[Counterexample]
    modes: list[ModeSummary]
    faults_solved: int
    checks: int
    study: dict
    assumptions: list[str] = field(default_factory=list)
    faultline_version: str = __version__
    schema_version: str = "0.1"

    @property
    def passed(self) -> bool:
        return not self.counterexamples

    @property
    def design_failures(self) -> list[Counterexample]:
        return [c for c in self.counterexamples if not c.mismatch]

    @property
    def mismatch_failures(self) -> list[Counterexample]:
        return [c for c in self.counterexamples if c.mismatch]

    def passing_modes(self, include_mismatch: bool = False) -> list[str]:
        """Modes with no failure under their intended setting group.

        With ``include_mismatch=True`` a mode must also pass under every other
        setting group, so it stays protected if a group change fails.
        """
        return [m.id for m in self.modes
                if (m.passes_all_groups if include_mismatch else m.passes)]

    def to_dict(self) -> dict:
        return {
            "faultline_version": self.faultline_version,
            "schema_version": self.schema_version,
            "network": self.network,
            "passed": self.passed,
            "summary": {
                "faults_solved": self.faults_solved,
                "rule_checks": self.checks,
                "counterexamples": len(self.counterexamples),
                "design_failures": len(self.design_failures),
                "mismatch_failures": len(self.mismatch_failures),
                "passing_modes": self.passing_modes(),
                "passing_modes_all_groups": self.passing_modes(include_mismatch=True),
            },
            "modes": [asdict(m) | {"passes": m.passes, "passes_all_groups": m.passes_all_groups}
                      for m in self.modes],
            "study": self.study,
            "assumptions": self.assumptions,
            "counterexamples": [c.to_dict() for c in self.counterexamples],
            "notes": [
                ("Times are seconds. null means infinite: t_min null = cannot trip, "
                "t_max null = might never trip."),
                "Curves are generic, from public standards' device classes, not product curves.",
                ("Phasor-domain steady state. The first 40-80 ms of inverter fault current "
                "(settling) is not modelled."),
            ],
        }

    def to_json(self, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent)


# ----------------------------------------------------------------------- helpers


@dataclass
class _Path:
    source: str
    devices: list[str]  # ordered from the fault outward


def _source_paths(net: Network, mode: str, res: FaultResult, min_a: float) -> list[_Path]:
    out = []
    for sid in net.mode(mode).sources:
        sc = res.source_currents.get(sid)
        if sc is None or sc.current.max_phase_a < min_a:
            continue
        steps = net.path(mode, net.source(sid).bus, res.bus)
        if steps is None:
            continue
        ordered: list[str] = []
        for brid, u, _v in steps:  # source -> fault
            br = net.branch(brid)
            on = net.devices_on(brid)
            near_u = "from" if br.from_bus == u else "to"
            ordered += [d.id for d in on if d.end == near_u]
            ordered += [d.id for d in on if d.end != near_u]
        ordered.reverse()
        out.append(_Path(sid, ordered))
    return out


def _reachable(net: Network, mode: str, start: str, removed_branch: str) -> set[str]:
    adj = net.adjacency(mode)
    seen = {start}
    q = deque([start])
    while q:
        u = q.popleft()
        for v, br in adj[u]:
            if br != removed_branch and v not in seen:
                seen.add(v)
                q.append(v)
    return seen


MAX_PATHS_PER_FAULT = 500


def _projection(dev: TerminalCurrent, ref: TerminalCurrent) -> float | None:
    """Cosine of the angle between a terminal current and the fault current.

    The three phase phasors are treated as one complex vector. Positive means
    the current flows from the terminal's bus into the element in the same
    sense as the fault current flows into the fault. None if either is zero.
    """
    a, b = dev.phasors, ref.phasors
    num = sum((x * y.conjugate()).real for x, y in zip(a, b))
    den = math.sqrt(sum(abs(x) ** 2 for x in a) * sum(abs(y) ** 2 for y in b))
    if den <= 0:
        return None
    return num / den


def device_direction(net: Network, res: FaultResult, dev_id: str) -> str:
    """'forward', 'reverse' or 'unknown' for the current a device measures in ``res``.

    Forward means fault current flows from the device's bus into its branch.
    """
    cos = _projection(res.device_currents[dev_id], res.fault)
    if cos is None:
        return "unknown"
    lim = math.sin(math.radians(net.study.direction_margin_deg))
    if cos > lim:
        return "forward"
    if cos < -lim:
        return "reverse"
    return "unknown"


def _direction_state(net: Network, res: FaultResult, dev_id: str) -> str:
    """'free' (non-directional or direction matches), 'blocked' or 'unknown'."""
    dev = net.device(dev_id)
    want = getattr(dev, "directional", None)
    if want is None:
        return "free"
    seen = device_direction(net, res, dev_id)
    if seen == "unknown":
        return "unknown"
    return "free" if seen == want else "blocked"


def _directional_interval(net: Network, res: FaultResult, dev_id: str, iv: Interval) -> Interval:
    state = _direction_state(net, res, dev_id)
    if state == "blocked":
        return Interval(math.inf, math.inf)
    if state == "unknown":
        return Interval(iv.t_min, math.inf)
    return iv


def _drop_blocked(net: Network, res: FaultResult, paths: list[_Path]) -> list[_Path]:
    if not any(getattr(d, "directional", None) for d in net.devices):
        return paths
    return [_Path(p.source, [d for d in p.devices if _direction_state(net, res, d) != "blocked"])
            for p in paths]


def _flow_graph(net: Network, mode: str, res: FaultResult, min_a: float) -> dict[str, list[tuple[str, str]]]:
    """Directed graph of fault-current flow: bus -> [(next bus, branch)]."""
    g: dict[str, list[tuple[str, str]]] = {b.id: [] for b in net.buses}
    for br in net.closed_branches(mode):
        cur = res.branch_currents.get(br.id)
        if cur is None:
            continue
        i_from = cur[0]
        if i_from.max_phase_a < min_a:
            continue
        cos = _projection(i_from, res.fault)
        if cos is None:
            continue
        if cos >= 0:
            g[br.from_bus].append((br.to_bus, br.id))
        else:
            g[br.to_bus].append((br.from_bus, br.id))
    return g


def _ordered_devices(net: Network, steps: list[tuple[str, str, str]]) -> list[str]:
    ordered: list[str] = []
    for brid, u, _v in steps:  # source -> fault
        br = net.branch(brid)
        on = net.devices_on(brid)
        near_u = "from" if br.from_bus == u else "to"
        ordered += [d.id for d in on if d.end == near_u]
        ordered += [d.id for d in on if d.end != near_u]
    ordered.reverse()
    return ordered


def _meshed_paths(net: Network, mode: str, res: FaultResult, min_a: float) -> list[_Path]:
    """All simple fault-current paths from each in-service source to the fault bus."""
    g = _flow_graph(net, mode, res, min_a)
    out: list[_Path] = []
    for sid in net.mode(mode).sources:
        sc = res.source_currents.get(sid)
        if sc is None or sc.current.max_phase_a < min_a:
            continue
        start = net.source(sid).bus
        if start == res.bus:
            out.append(_Path(sid, []))
            continue
        stack: list[tuple[str, list[tuple[str, str, str]], set[str]]] = [(start, [], {start})]
        found = 0
        while stack:
            u, steps, seen = stack.pop()
            if u == res.bus:
                out.append(_Path(sid, _ordered_devices(net, steps)))
                found += 1
                if found >= MAX_PATHS_PER_FAULT:
                    raise ModelError(
                        f"more than {MAX_PATHS_PER_FAULT} fault paths from {sid} to {res.bus} "
                        f"in mode {mode}; the meshed checker is meant for small networks")
                continue
            for v, br in g[u]:
                if v not in seen:
                    stack.append((v, [*steps, (br, u, v)], seen | {v}))
    return out


def _reach_without(net: Network, mode: str, start: str, removed_bus: str,
                   removed_branch: str | None) -> set[str]:
    adj = net.adjacency(mode)
    if start == removed_bus:
        return set()
    seen = {start}
    q = deque([start])
    while q:
        u = q.popleft()
        for v, br in adj[u]:
            if br == removed_branch or v == removed_bus or v in seen:
                continue
            seen.add(v)
            q.append(v)
    return seen


def _fmt_t(t: float) -> str:
    return "inf" if not math.isfinite(t) else f"{t:.3g} s"


# ------------------------------------------------------------------------- check


def check_network(
    network: Network,
    *,
    modes: list[str] | None = None,
    cases: tuple[str, ...] = ("max", "min"),
    fault_types: list[str] | None = None,
) -> Report:
    """Run every check on every mode, setting group, case, bus and fault type.

    Returns a :class:`Report` whose counterexamples are ranked: failures under
    the intended setting group first, then by severity, then by time shortfall.
    """
    st = network.study
    margin, smargin = st.selectivity_margin_s, st.survival_margin_s
    tmax_allowed, min_a = st.max_clearing_time_s, st.min_current_a
    groups_all: list[str | None] = list(network.setting_groups()) or [None]
    types = fault_types or st.fault_types
    mode_ids = modes or [m.id for m in network.modes]

    raw: dict[tuple, Counterexample] = {}
    summaries: list[ModeSummary] = []
    n_faults = n_checks = 0
    curve_cache: dict[tuple[str, str | None], Curve] = {}

    def curve(dev_id: str, g: str | None) -> Curve:
        key = (dev_id, g)
        if key not in curve_cache:
            curve_cache[key] = curve_for(network.device(dev_id), g)
        return curve_cache[key]

    def add(cx: Counterexample, g: str | None) -> None:
        key = (
            cx.rule, cx.mode, cx.case, cx.bus, cx.fault_type,
            tuple((d.id, d.group, round(d.t_min, 6) if math.isfinite(d.t_min) else "inf",
                   round(d.t_max, 6) if math.isfinite(d.t_max) else "inf")
                  for d in cx.devices),
            cx.source.id if cx.source else None,
        )
        if key in raw:
            if g not in raw[key].groups:
                raw[key].groups.append(g)
        else:
            cx.groups = [g]
            raw[key] = cx

    for mode in mode_ids:
        m = network.mode(mode)
        radial = network.is_radial(mode)
        if not radial and network.schema_version == "0.1":
            raise ModelError(
                f"mode {mode}: the network has a closed loop. The v0.1 checker needs a radial "
                "network in each mode (the fault solver itself handles loops). Set "
                "schema_version to '0.2' to use the meshed checker."
            )
        summary = ModeSummary(mode, m.setting_group, groups_all)
        summaries.append(summary)
        solvers = {case: FaultSolver(network, mode, case) for case in cases}
        buses = [b for b in next(iter(solvers.values())).buses if network.bus(b).fault_study]
        for bus in buses:
            for ft in types:
                results = {}
                for case, solver in solvers.items():
                    res = solver.solve(bus, ft)
                    results[case] = res
                    n_faults += 1
                    summary.faults_solved += 1
                    paths = _fault_paths(network, mode, res, min_a, radial)
                    for g in groups_all:
                        n_checks += _check_fault(
                            network, mode, case, res, paths, g, curve, add,
                            margin, smargin, tmax_allowed, min_a, radial,
                        )
                if "max" in results and "min" in results:
                    for g in groups_all:
                        n_checks += _check_between(
                            network, mode, results["max"], results["min"], g, curve, add,
                            margin, min_a, radial,
                        )

    cxs = list(raw.values())
    cxs.sort(key=lambda c: (
        c.mismatch, SEVERITY_ORDER[c.severity],
        -(c.shortfall_s if math.isfinite(c.shortfall_s) else 1e9),
        c.mode, c.case, c.bus, c.fault_type,
    ))
    for s in summaries:
        s.design_failures = sum(1 for c in cxs if c.mode == s.id and not c.mismatch)
        s.mismatch_failures = sum(1 for c in cxs if c.mode == s.id and c.mismatch)
    return Report(
        network=network.name, counterexamples=cxs, modes=summaries, faults_solved=n_faults,
        checks=n_checks, study=st.model_dump(mode="json"), assumptions=list(network.assumptions),
        schema_version=network.schema_version,
    )


def _path_pairs(devices: list[str], t_max, radial: bool):
    """(down, up) pairs to check on one path (devices ordered from the fault outward).

    Radial: consecutive devices, as in v0.1. Meshed: each device against the
    fastest sure-clearing device nearer the fault on the same path, because
    in a mesh two consecutive devices need not be equivalent (one may carry
    only a small share of the current that the other interrupts).
    """
    if radial:
        yield from itertools.pairwise(devices)
        return
    for k in range(1, len(devices)):
        down = min(devices[:k], key=lambda d: (t_max(d), devices.index(d)))
        yield down, devices[k]


def _fault_paths(net: Network, mode: str, res: FaultResult, min_a: float,
                 radial: bool) -> list[_Path]:
    paths = _source_paths(net, mode, res, min_a) if radial else _meshed_paths(net, mode, res, min_a)
    return _drop_blocked(net, res, paths)


def _pair_relevance(net: Network, mode: str, fault_bus: str, radial: bool):
    """Return ``relevant(src_bus, down, up)``: does the pair's order change what stays supplied?

    Radial modes use the v0.1 rule (loads reachable from the source after
    opening each device). Meshed modes remove the faulted bus as well,
    because opening a single device in a ring rarely disconnects anything.
    """
    cache: dict[tuple[str, str], frozenset[str]] = {}

    def kept(src_bus: str, dev_id: str) -> frozenset[str]:
        key = (src_bus, dev_id)
        if key not in cache:
            br = net.device(dev_id).branch
            reach = (_reachable(net, mode, src_bus, br) if radial
                     else _reach_without(net, mode, src_bus, fault_bus, br))
            cache[key] = frozenset(b for b in reach if net.bus(b).has_load)
        return cache[key]

    def relevant(src_bus: str, down: str, up: str) -> bool:
        return kept(src_bus, down) != kept(src_bus, up)

    return relevant


def _check_fault(net, mode, case, res, paths, g, curve, add, margin, smargin, tmax_allowed,
                 min_a, radial=True) -> int:
    intended = net.mode(mode).setting_group
    inst_zone = net.study.instantaneous_zone_s
    checks = 0

    def witness(dev_id: str) -> DeviceWitness:
        dev = net.device(dev_id)
        cur = res.device_currents[dev_id]
        iv: Interval = curve(dev_id, g).interval(cur.max_phase_a, cur.residual_a)
        if getattr(dev, "directional", None) is not None:
            iv = _directional_interval(net, res, dev_id, iv)
        grp = dev.group_for(g) if isinstance(dev, TripUnit) else None
        return DeviceWitness(dev_id, dev.kind, grp, cur.max_phase_a, cur.residual_a,
                             iv.t_min, iv.t_max)

    def cx(rule, severity, devices, source, requirement, shortfall, message):
        return Counterexample(
            rule=rule, severity=severity, mode=mode, case=case, bus=res.bus,
            fault_type=res.fault_type, groups=[g], intended_group=intended,
            fault_current_a=res.fault_current_a, devices=devices, source=source,
            requirement=requirement, shortfall_s=shortfall, message=message,
        )

    relevant = _pair_relevance(net, mode, res.bus, radial)

    def sel_severity(wu: DeviceWitness) -> str:
        return "unproven" if wu.t_min < inst_zone else "non-selective"

    # -- selectivity
    seen_pairs: set[tuple[str, str]] = set()
    wcache: dict[str, DeviceWitness] = {}

    def t_max(dev_id: str) -> float:
        if dev_id not in wcache:
            wcache[dev_id] = witness(dev_id)
        return wcache[dev_id].t_max

    for p in paths:
        src_bus = net.source(p.source).bus
        for down, up in _path_pairs(p.devices, t_max, radial):
            if (down, up) in seen_pairs:
                continue
            seen_pairs.add((down, up))
            if not relevant(src_bus, down, up):
                continue
            checks += 1
            wd, wu = witness(down), witness(up)
            if not math.isfinite(wu.t_min):
                continue
            if not math.isfinite(wd.t_max):
                add(cx("selectivity", sel_severity(wu), [wd, wu], None,
                       f"{down}.t_max + {margin} s <= {up}.t_min",
                       math.inf,
                       f"{down} might not trip at {wd.current_a:.0f} A, but {up} can trip "
                       f"from {_fmt_t(wu.t_min)}"), g)
            elif wd.t_max + margin > wu.t_min:
                short = wd.t_max + margin - wu.t_min
                sev = sel_severity(wu)
                note = (" Curves cannot decide below "
                        f"{inst_zone} s; check a maker's selectivity table.") if sev == "unproven" else ""
                add(cx("selectivity", sev, [wd, wu], None,
                       f"{down}.t_max + {margin} s <= {up}.t_min", short,
                       f"{down} clears by {_fmt_t(wd.t_max)} but {up} can trip from "
                       f"{_fmt_t(wu.t_min)} (margin {margin} s).{note}"), g)

    # -- sensitivity (min case)
    if case == "min":
        checks += 1
        if res.fault_current_a < min_a:
            add(cx("sensitivity", "uncleared", [], None,
                   f"fault current >= {min_a} A", math.inf,
                   f"{res.fault_type} fault current is {res.fault_current_a:.2f} A; no "
                   "overcurrent device can detect it (check the zero-sequence path)"), g)
        reported_best: set[str] = set()
        for p in paths:
            checks += 1
            src = net.source(p.source)
            if isinstance(src, InverterSource) and src.overload_trip is not None:
                sc = res.source_currents[p.source]
                t_off = src.overload_trip.survival_time(sc.current.max_phase_a / sc.rated_a)
                if t_off <= tmax_allowed:
                    continue  # the inverter clears its own contribution by shutting down
            ws = [witness(d) for d in p.devices]
            if not ws:
                add(cx("sensitivity", "uncleared", [], None,
                       f"a device between {p.source} and the fault", math.inf,
                       f"no protective device between source {p.source} and the fault"), g)
                continue
            best = min(ws, key=lambda w: w.t_max)
            if best.t_max > tmax_allowed and best.id not in reported_best:
                reported_best.add(best.id)
                add(cx("sensitivity", "uncleared", ws, None,
                       f"min(t_max) <= {tmax_allowed} s on the path from {p.source}",
                       best.t_max - tmax_allowed,
                       f"no device on the path from {p.source} clears within {tmax_allowed} s "
                       f"(fastest sure clearing: {best.id} at {_fmt_t(best.t_max)})"), g)

    # -- source survival
    if not radial:
        return checks + _survival_meshed(net, mode, res, paths, witness, cx, add, g, smargin)
    for p in paths:
        src = net.source(p.source)
        if not isinstance(src, InverterSource) or src.overload_trip is None:
            continue
        sc = res.source_currents[p.source]
        i_pu = sc.current.max_phase_a / sc.rated_a
        t_s = src.overload_trip.survival_time_min(i_pu)
        if not math.isfinite(t_s):
            continue
        src_bus = src.bus
        candidates = []
        for d in p.devices:
            reach = _reachable(net, mode, src_bus, net.device(d).branch)
            if any(net.bus(b).has_load for b in reach):
                candidates.append((d, reach))
        if not candidates:
            continue
        checks += 1
        ws = {d: witness(d) for d, _ in candidates}
        d_iso, reach = min(candidates, key=lambda c: ws[c[0]].t_max)
        t_iso = ws[d_iso].t_max
        if t_iso + smargin <= t_s:
            continue
        others = [
            s for s in net.mode(mode).sources
            if s != p.source and net.source(s).bus in reach and net.is_voltage_forming(s, mode)
        ]
        sw = SourceWitness(p.source, sc.current.max_phase_a, sc.limit_a, sc.demand_a,
                           sc.saturated, t_s, bool(others))
        severity = "source lost" if others else "supply lost"
        consequence = ("the rest of the system stays on " + ", ".join(others)) if others else (
            "the healthy part of the system loses supply")
        add(cx("source_survival", severity, [ws[d_iso]], sw,
               f"{d_iso}.t_max + {smargin} s <= {p.source} survival time",
               t_iso + smargin - t_s if math.isfinite(t_iso) else math.inf,
               f"{p.source} carries {sc.current.max_phase_a:.0f} A and shuts down after "
               f"{_fmt_t(t_s)}, before {d_iso} isolates the fault ({_fmt_t(t_iso)}); "
               f"{consequence}"), g)
    return checks


def _survival_meshed(net, mode, res, paths, witness, cx, add, g, smargin) -> int:
    """Source survival when an inverter has several paths to the fault.

    The fault is isolated from the inverter when every path is open, so
    ``t_isolate`` is the largest, over its paths, of the fastest sure clearing
    on that path. The rule applies only if the inverter still reaches a load
    bus once the faulted bus is gone.
    """
    checks = 0
    by_src: dict[str, list[_Path]] = {}
    for p in paths:
        by_src.setdefault(p.source, []).append(p)
    for sid, ps in by_src.items():
        src = net.source(sid)
        if not isinstance(src, InverterSource) or src.overload_trip is None:
            continue
        sc = res.source_currents[sid]
        t_s = src.overload_trip.survival_time_min(sc.current.max_phase_a / sc.rated_a)
        if not math.isfinite(t_s):
            continue
        reach = _reach_without(net, mode, src.bus, res.bus, None)
        if not any(net.bus(b).has_load for b in reach):
            continue
        if any(not p.devices for p in ps):
            continue  # a path with no device: the sensitivity rule reports it
        checks += 1
        per_path = [min((witness(d) for d in p.devices), key=lambda w: w.t_max) for p in ps]
        w_iso = max(per_path, key=lambda w: w.t_max)
        t_iso = w_iso.t_max
        if t_iso + smargin <= t_s:
            continue
        others = [s for s in net.mode(mode).sources
                  if s != sid and net.source(s).bus in reach and net.is_voltage_forming(s, mode)]
        sw = SourceWitness(sid, sc.current.max_phase_a, sc.limit_a, sc.demand_a,
                           sc.saturated, t_s, bool(others))
        severity = "source lost" if others else "supply lost"
        consequence = ("the rest of the system stays on " + ", ".join(others)) if others else (
            "the healthy part of the system loses supply")
        add(cx("source_survival", severity, [w_iso], sw,
               f"every path from {sid} open: max_paths(min t_max) + {smargin} s <= survival time",
               t_iso + smargin - t_s if math.isfinite(t_iso) else math.inf,
               f"{sid} carries {sc.current.max_phase_a:.0f} A and shuts down after "
               f"{_fmt_t(t_s)}, before the last of its {len(ps)} fault paths is opened "
               f"({w_iso.id} at {_fmt_t(t_iso)}); {consequence}"), g)
    return checks


BETWEEN_SAMPLES = 12


def _pair_fails(cv_d: Curve, cv_u: Curve, c_d, c_u, margin: float) -> bool:
    ivd = cv_d.interval(c_d.max_phase_a, c_d.residual_a)
    ivu = cv_u.interval(c_u.max_phase_a, c_u.residual_a)
    return math.isfinite(ivu.t_min) and ivd.t_max + margin > ivu.t_min


def _lerp_log(a: float, b: float, t: float) -> float:
    if a <= 0 or b <= 0:
        return a + t * (b - a)
    return math.exp(math.log(a) + t * (math.log(b) - math.log(a)))


def _check_between(net, mode, res_max, res_min, g, curve, add, margin, min_a, radial=True) -> int:
    """Selectivity at fault currents between the min and max cases.

    Both devices' currents are interpolated on a log scale between their min-
    and max-case values. If the pair passes at both end points but fails at a
    sample in between, the worst sample becomes a counterexample with case
    ``between``.
    """
    intended = net.mode(mode).setting_group
    inst_zone = net.study.instantaneous_zone_s
    checks = 0
    seen: set[tuple[str, str]] = set()
    relevant = _pair_relevance(net, mode, res_max.bus, radial)
    def t_max_at_max(dev_id: str) -> float:
        cur = res_max.device_currents[dev_id]
        iv = curve(dev_id, g).interval(cur.max_phase_a, cur.residual_a)
        return _directional_interval(net, res_max, dev_id, iv).t_max

    for p in _fault_paths(net, mode, res_max, min_a, radial):
        src_bus = net.source(p.source).bus
        for down, up in _path_pairs(p.devices, t_max_at_max, radial):
            if (down, up) in seen:
                continue
            seen.add((down, up))
            if not relevant(src_bus, down, up):
                continue
            if any(_direction_state(net, r, d) != "free"
                   for r in (res_max, res_min) for d in (down, up)
                   if getattr(net.device(d), "directional", None) is not None):
                continue  # direction not certain at both ends of the range
            cd = (res_min.device_currents[down], res_max.device_currents[down])
            cu = (res_min.device_currents[up], res_max.device_currents[up])
            if min(c.max_phase_a for c in cd + cu) < min_a:
                continue
            checks += 1

            cv_d, cv_u = curve(down, g), curve(up, g)
            if any(_pair_fails(cv_d, cv_u, a, b, margin) for a, b in zip(cd, cu)):
                continue  # already reported at an end point
            worst = None
            for k in range(1, BETWEEN_SAMPLES):
                t = k / BETWEEN_SAMPLES
                idp = _lerp_log(cd[0].max_phase_a, cd[1].max_phase_a, t)
                idr = _lerp_log(cd[0].residual_a, cd[1].residual_a, t)
                iup = _lerp_log(cu[0].max_phase_a, cu[1].max_phase_a, t)
                iur = _lerp_log(cu[0].residual_a, cu[1].residual_a, t)
                ivd = curve(down, g).interval(idp, idr)
                ivu = curve(up, g).interval(iup, iur)
                if not math.isfinite(ivu.t_min):
                    continue
                short = math.inf if not math.isfinite(ivd.t_max) else (
                    ivd.t_max + margin - ivu.t_min)
                if short > 0 and (worst is None or short > worst[0]):
                    i_f = _lerp_log(res_min.fault_current_a, res_max.fault_current_a, t)
                    worst = (short, idp, idr, ivd, iup, iur, ivu, i_f)
            if worst is None:
                continue
            short, idp, idr, ivd, iup, iur, ivu, i_f = worst
            dd, du = net.device(down), net.device(up)
            wd = DeviceWitness(down, dd.kind, dd.group_for(g) if isinstance(dd, TripUnit) else None,
                               idp, idr, ivd.t_min, ivd.t_max)
            wu = DeviceWitness(up, du.kind, du.group_for(g) if isinstance(du, TripUnit) else None,
                               iup, iur, ivu.t_min, ivu.t_max)
            sev = "unproven" if wu.t_min < inst_zone else "non-selective"
            add(Counterexample(
                rule="selectivity", severity=sev, mode=mode, case="between", bus=res_max.bus,
                fault_type=res_max.fault_type, groups=[g], intended_group=intended,
                fault_current_a=i_f, devices=[wd, wu], source=None,
                requirement=f"{down}.t_max + {margin} s <= {up}.t_min",
                shortfall_s=short,
                message=(f"at an intermediate fault current ({i_f:.0f} A, between the min and max "
                         f"cases) {down} clears by {_fmt_t(wd.t_max)} but {up} can trip from "
                         f"{_fmt_t(wu.t_min)}"),
            ), g)
    return checks


def passing_modes(network: Network, include_mismatch: bool = False) -> list[str]:
    """Ids of modes that pass every check under their intended setting group.

    With ``include_mismatch=True`` a mode must also pass under every other
    setting group. This is the query a dispatcher uses to restrict itself to
    protection-verified modes.
    """
    return check_network(network).passing_modes(include_mismatch=include_mismatch)
