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

The checker needs each mode to be radial (one path per source). The fault
solver itself handles meshed networks.
"""

from __future__ import annotations

import json
import math
from collections import deque
from dataclasses import asdict, dataclass, field

from . import __version__
from .devices import Curve, Interval, curve_for
from .fault import FaultResult, FaultSolver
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
        if not network.is_radial(mode):
            raise ModelError(
                f"mode {mode}: the network has a closed loop. The v0.1 checker needs a radial "
                "network in each mode (the fault solver itself handles loops)."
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
                    paths = _source_paths(network, mode, res, min_a)
                    for g in groups_all:
                        n_checks += _check_fault(
                            network, mode, case, res, paths, g, curve, add,
                            margin, smargin, tmax_allowed, min_a,
                        )
                if "max" in results and "min" in results:
                    for g in groups_all:
                        n_checks += _check_between(
                            network, mode, results["max"], results["min"], g, curve, add,
                            margin, min_a,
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
    )


def _check_fault(net, mode, case, res, paths, g, curve, add, margin, smargin, tmax_allowed,
                 min_a) -> int:
    intended = net.mode(mode).setting_group
    inst_zone = net.study.instantaneous_zone_s
    checks = 0

    def witness(dev_id: str) -> DeviceWitness:
        dev = net.device(dev_id)
        cur = res.device_currents[dev_id]
        iv: Interval = curve(dev_id, g).interval(cur.max_phase_a, cur.residual_a)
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

    def load_kept(src_bus: str, dev_id: str) -> frozenset[str]:
        reach = _reachable(net, mode, src_bus, net.device(dev_id).branch)
        return frozenset(b for b in reach if net.bus(b).has_load)

    def sel_severity(wu: DeviceWitness) -> str:
        return "unproven" if wu.t_min < inst_zone else "non-selective"

    # -- selectivity
    seen_pairs: set[tuple[str, str]] = set()
    for p in paths:
        src_bus = net.source(p.source).bus
        for down, up in zip(p.devices, p.devices[1:]):
            if (down, up) in seen_pairs:
                continue
            seen_pairs.add((down, up))
            if load_kept(src_bus, down) == load_kept(src_bus, up):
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


BETWEEN_SAMPLES = 12


def _pair_fails(cv_d: Curve, cv_u: Curve, c_d, c_u, margin: float) -> bool:
    ivd = cv_d.interval(c_d.max_phase_a, c_d.residual_a)
    ivu = cv_u.interval(c_u.max_phase_a, c_u.residual_a)
    return math.isfinite(ivu.t_min) and ivd.t_max + margin > ivu.t_min


def _lerp_log(a: float, b: float, t: float) -> float:
    if a <= 0 or b <= 0:
        return a + t * (b - a)
    return math.exp(math.log(a) + t * (math.log(b) - math.log(a)))


def _check_between(net, mode, res_max, res_min, g, curve, add, margin, min_a) -> int:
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
    for p in _source_paths(net, mode, res_max, min_a):
        src_bus = net.source(p.source).bus
        for down, up in zip(p.devices, p.devices[1:]):
            if (down, up) in seen:
                continue
            seen.add((down, up))
            keep_d = _reachable(net, mode, src_bus, net.device(down).branch)
            keep_u = _reachable(net, mode, src_bus, net.device(up).branch)
            if {b for b in keep_d if net.bus(b).has_load} == {
                    b for b in keep_u if net.bus(b).has_load}:
                continue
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
