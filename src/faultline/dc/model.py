"""Typed model of a DC zone (schema 0.2 ``dc`` section).

A DC zone has buses with capacitance, cables and links with loop resistance
and inductance, converter-fed sources with current limits, constant-power
loads (some with pulse profiles), solid-state circuit breakers (SSCBs) and DC
fuses. Values are loop values (both poles). Units are in field names.

Conventions:

* A converter with ``role: voltage`` regulates its bus: its current command
  is ``(v_set - v) / droop_ohm``, limited to ``[-reverse_limit, limit]`` and
  followed through a first-order current loop with ``tau_ms``.
* A converter with ``role: smoothing`` is an energy-magazine front end in the
  style of Oriti et al. 2023: its power reference is a low-pass filtered copy
  of the power measured on the ``measure`` branches (time constant
  ``smoothing_tau_s``; 0 means it follows the measured power through its
  current loop only).
* A converter blocks (current to zero, for good) if its bus voltage stays
  below ``uv_block_pu`` for ``uv_block_ms``. This is converter self-
  protection, the basis of breakerless schemes.
* A device measures the current flowing from its bus into its branch.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..model import ModelError

__all__ = [
    "SSCB",
    "Converter",
    "DCBranch",
    "DCBus",
    "DCDevice",
    "DCFuse",
    "DCLoad",
    "DCMode",
    "DCStudy",
    "DCSystem",
    "dc_system_from_dict",
]


class _M(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class DCBus(_M):
    id: str
    v_nom: float = Field(gt=0, description="Nominal pole-to-pole voltage in V.")
    c_mf: float = Field(gt=0, description="Bus capacitance in mF (converter DC links).")
    has_load: bool = True
    fault_study: bool = True
    description: str = ""


class DCBranch(_M):
    id: str
    from_bus: str = Field(alias="from")
    to_bus: str = Field(alias="to")
    kind: Literal["cable", "link"] = "cable"
    length_m: float | None = Field(None, gt=0)
    r_mohm_per_m: float | None = Field(None, gt=0, description="Loop resistance, mOhm/m.")
    l_uh_per_m: float | None = Field(None, gt=0, description="Loop inductance, uH/m.")
    r_mohm: float | None = Field(None, gt=0, description="Link loop resistance, mOhm.")
    l_uh: float | None = Field(None, gt=0, description="Link loop inductance, uH.")
    bus_tie: bool = Field(False, description="True for a busbar division (bus-tie).")
    description: str = ""

    @model_validator(mode="after")
    def _params(self) -> DCBranch:
        if self.kind == "cable":
            if None in (self.length_m, self.r_mohm_per_m, self.l_uh_per_m):
                raise ValueError(f"cable {self.id}: give length_m, r_mohm_per_m, l_uh_per_m")
        elif None in (self.r_mohm, self.l_uh):
            raise ValueError(f"link {self.id}: give r_mohm and l_uh")
        return self

    @property
    def r_ohm(self) -> float:
        if self.kind == "cable":
            return self.length_m * self.r_mohm_per_m / 1000.0  # type: ignore[operator]
        return self.r_mohm / 1000.0  # type: ignore[operator]

    @property
    def l_h(self) -> float:
        if self.kind == "cable":
            return self.length_m * self.l_uh_per_m * 1e-6  # type: ignore[operator]
        return self.l_uh * 1e-6  # type: ignore[operator]


class Converter(_M):
    id: str
    bus: str
    role: Literal["voltage", "smoothing"]
    rated_a: float = Field(gt=0)
    current_limit_pu: float = Field(1.5, gt=0)
    reverse_limit_pu: float = Field(0.0, ge=0)
    v_set_pu: float = Field(1.0, gt=0)
    droop_ohm: float = Field(0.01, gt=0)
    tau_ms: float = Field(0.5, gt=0, description="Current-loop time constant.")
    smoothing_tau_s: float = Field(0.0, ge=0)
    measure: list[str] = Field(default_factory=list)
    uv_block_pu: float | None = Field(0.5, gt=0, lt=1)
    uv_block_ms: float = Field(5.0, gt=0)
    basis: str = Field(min_length=1)
    description: str = ""

    @property
    def limit_a(self) -> float:
        return self.current_limit_pu * self.rated_a


class DCLoad(_M):
    id: str
    bus: str
    p_kw: float = Field(ge=0, description="Steady (pre-event) power.")
    ramp_kw_per_ms: float | None = Field(
        None, gt=0, description="Slew limit of the load's own input converter (soft start).",
    )
    steps: list[tuple[float, float, float]] | None = Field(
        None, description="Pulse profile [t_start_s, t_end_s, kW]; p_kw applies outside it.",
    )
    basis: str = Field(min_length=1)
    description: str = ""

    def power_at(self, t: float) -> float:
        if self.steps:
            for a, b, v in self.steps:
                if a <= t < b:
                    return v
        return self.p_kw

    def first_rise_s(self) -> float | None:
        if not self.steps:
            return None
        for a, _b, v in sorted(self.steps):
            if v > self.p_kw:
                return a
        return None


class SSCB(_M):
    """Solid-state breaker: an overcurrent element and an optional di/dt element."""

    kind: Literal["sscb"] = "sscb"
    id: str
    branch: str
    end: Literal["from", "to"] = "from"
    i_trip_a: float = Field(gt=0)
    i_trip_tol: float = Field(0.05, ge=0, lt=1)
    t_detect_us: float = Field(10.0, ge=0, description="Time above threshold before trip.")
    t_detect_tol: float = Field(0.2, ge=0, lt=1)
    didt_trip_a_per_us: float | None = Field(None, gt=0)
    didt_tol: float = Field(0.1, ge=0, lt=1)
    didt_window_us: float = Field(20.0, gt=0)
    t_interrupt_us: float = Field(5.0, ge=0)
    directional: Literal["forward", "reverse"] | None = Field(
        None,
        description="forward: trips only for current from its bus into its branch; "
                    "reverse: only for current out of the branch into its bus.",
    )
    basis: str = Field(min_length=1)
    description: str = ""


class DCFuse(_M):
    kind: Literal["fuse"] = "fuse"
    id: str
    branch: str
    end: Literal["from", "to"] = "from"
    rating_a: float = Field(gt=0)
    i2t_melt_a2s: float = Field(gt=0)
    i2t_clear_a2s: float = Field(gt=0)
    tol: float = Field(0.1, ge=0, lt=1)
    cyclic_factor: float = Field(
        1.0, gt=0, le=1, description="Derating of rating_a for cyclic (pulse) duty.",
    )
    basis: str = Field(min_length=1)
    description: str = ""


DCDevice = Annotated[SSCB | DCFuse, Field(discriminator="kind")]


class DCMode(_M):
    id: str
    sources: list[str]
    open: list[str] = Field(default_factory=list)
    description: str = ""


class DCStudy(_M):
    dt_us: float = Field(2.0, gt=0)
    t_end_ms: float = Field(10.0, gt=0)
    r_fault_bolted_ohm: float = Field(0.001, gt=0)
    r_fault_high_ohm: float = Field(
        0.5, gt=0, description="High-resistance fault for the min case (assumption).",
    )
    selectivity_margin_us: float = Field(20.0, ge=0)
    max_clearing_ms: float = Field(5.0, gt=0)
    pulse_margin: float = Field(
        0.1, ge=0, description="Required margin of thresholds above pulse peaks (fraction).",
    )
    pulse_window_ms: float = Field(10.0, gt=0)
    quasi_static_dt_s: float = Field(0.005, gt=0)
    smoothing_sweep_s: list[float] = Field(default_factory=lambda: [0.0, 0.01, 0.05, 0.32, 1.0])
    coupling_fault_bus: str | None = None
    min_current_a: float = Field(1.0, gt=0)


class DCSystem(_M):
    name: str
    description: str = ""
    buses: list[DCBus] = Field(min_length=1)
    branches: list[DCBranch] = Field(default_factory=list)
    converters: list[Converter] = Field(min_length=1)
    loads: list[DCLoad] = Field(default_factory=list)
    devices: list[DCDevice] = Field(default_factory=list)
    modes: list[DCMode] = Field(min_length=1)
    study: DCStudy = Field(default_factory=DCStudy)
    assumptions: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate(self) -> DCSystem:
        ids: set[str] = set()
        for group in (self.buses, self.branches, self.converters, self.loads, self.devices):
            for it in group:
                if it.id in ids:
                    raise ValueError(f"duplicate id {it.id!r}")
                ids.add(it.id)
        buses = {b.id for b in self.buses}
        brs = {b.id for b in self.branches}
        for br in self.branches:
            if br.from_bus not in buses or br.to_bus not in buses:
                raise ValueError(f"branch {br.id}: unknown bus")
        for x in (*self.converters, *self.loads):
            if x.bus not in buses:
                raise ValueError(f"{x.id}: unknown bus {x.bus!r}")
        for c in self.converters:
            for m in c.measure:
                if m not in brs:
                    raise ValueError(f"converter {c.id}: unknown measure branch {m!r}")
        for d in self.devices:
            if d.branch not in brs:
                raise ValueError(f"device {d.id}: unknown branch {d.branch!r}")
        cids = {c.id for c in self.converters}
        for m in self.modes:
            for s in m.sources:
                if s not in cids:
                    raise ValueError(f"mode {m.id}: unknown converter {s!r}")
            for b in m.open:
                if b not in brs:
                    raise ValueError(f"mode {m.id}: unknown branch {b!r}")
        if self.study.coupling_fault_bus and self.study.coupling_fault_bus not in buses:
            raise ValueError("study.coupling_fault_bus: unknown bus")
        return self

    # lookups
    def bus(self, i: str) -> DCBus:
        return {b.id: b for b in self.buses}[i]

    def branch(self, i: str) -> DCBranch:
        return {b.id: b for b in self.branches}[i]

    def converter(self, i: str) -> Converter:
        return {c.id: c for c in self.converters}[i]

    def device(self, i: str) -> SSCB | DCFuse:
        return {d.id: d for d in self.devices}[i]

    def mode(self, i: str) -> DCMode:
        return {m.id: m for m in self.modes}[i]

    def devices_on(self, branch: str) -> list[SSCB | DCFuse]:
        return [d for d in self.devices if d.branch == branch]

    def closed(self, mode: str) -> list[DCBranch]:
        op = set(self.mode(mode).open)
        return [b for b in self.branches if b.id not in op]

    def adjacency(self, mode: str, removed: str | None = None) -> dict[str, list[tuple[str, str]]]:
        adj: dict[str, list[tuple[str, str]]] = {b.id: [] for b in self.buses}
        for br in self.closed(mode):
            if br.id == removed:
                continue
            adj[br.from_bus].append((br.to_bus, br.id))
            adj[br.to_bus].append((br.from_bus, br.id))
        return adj

    def reach(self, mode: str, start: str, removed: str | None = None) -> set[str]:
        adj = self.adjacency(mode, removed)
        seen, stack = {start}, [start]
        while stack:
            u = stack.pop()
            for v, _ in adj[u]:
                if v not in seen:
                    seen.add(v)
                    stack.append(v)
        return seen

    def energised(self, mode: str) -> list[str]:
        e: set[str] = set()
        for s in self.mode(mode).sources:
            e |= self.reach(mode, self.converter(s).bus)
        return [b.id for b in self.buses if b.id in e]

    def is_radial(self, mode: str) -> bool:
        en = set(self.energised(mode))
        edges = [b for b in self.closed(mode) if b.from_bus in en]
        comps = 0
        seen: set[str] = set()
        for b in en:
            if b not in seen:
                comps += 1
                seen |= self.reach(mode, b)
        return len(edges) == len(en) - comps

    def path(self, mode: str, start: str, goal: str) -> list[tuple[str, str, str]] | None:
        adj = self.adjacency(mode)
        prev: dict[str, tuple[str, str] | None] = {start: None}
        stack = [start]
        while stack:
            u = stack.pop()
            for v, br in adj[u]:
                if v not in prev:
                    prev[v] = (u, br)
                    stack.append(v)
        if goal not in prev:
            return None
        steps = []
        node = goal
        while prev[node] is not None:
            u, br = prev[node]  # type: ignore[misc]
            steps.append((br, u, node))
            node = u
        return steps[::-1]


def dc_system_from_dict(data: dict) -> DCSystem:
    try:
        return DCSystem.model_validate(data)
    except Exception as exc:  # pydantic ValidationError
        raise ModelError(str(exc)) from exc
