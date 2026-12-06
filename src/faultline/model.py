"""Typed network model for Faultline (schema version 0.2, reads 0.1).

This module is the stable interface that other tools import. It holds data
and topology helpers only. It does no fault calculation and no curve maths.

A network has buses, branches (cables, transformers, switches), sources (grid
equivalents, synchronous gensets, inverters), optional grounding elements,
protective devices (fuses, MCBs, MCCB/ACB trip units with setting groups), and
operating modes. The full schema is documented in ``docs/model.md``.

Conventions:

* Every bus has a nominal line-to-line voltage ``kv``. Transformers use the
  nominal voltages of their two buses as the ratio (no off-nominal taps).
* A transformer's ``from`` bus is its HV winding. Its ``to`` bus is its LV
  winding. ``vector_group`` follows that order, for example ``Dyn11``.
* A protective device sits on a branch and measures the current at one end
  of it (``end: from`` or ``end: to``).
* Ids are unique across buses, branches, sources, grounding elements and
  devices, so a counterexample can name any element without ambiguity.

Schema 0.2 adds one optional field, ``TripUnit.directional``, and one study
parameter, ``Study.direction_margin_deg``. It also turns on the meshed
checker: a schema 0.2 network may have closed loops in a mode. A schema 0.1
file still loads and behaves as in v0.1 (the checker rejects loops).
"""

from __future__ import annotations

import itertools
import json
import math
import re
from collections import deque
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SCHEMA_VERSION = "0.2"
SUPPORTED_SCHEMA_VERSIONS = ("0.1", "0.2")

__all__ = [
    "MCB",
    "SCHEMA_VERSION",
    "SUPPORTED_SCHEMA_VERSIONS",
    "Branch",
    "Bus",
    "Cable",
    "Device",
    "Fuse",
    "FuseGates",
    "Genset",
    "GridSource",
    "Grounding",
    "InverterSource",
    "LSISettings",
    "LSITolerances",
    "Mode",
    "ModelError",
    "NegativeSequence",
    "Network",
    "OverloadCurve",
    "Source",
    "Study",
    "Switch",
    "Transformer",
    "TripUnit",
    "load_network",
    "network_from_dict",
]


class ModelError(ValueError):
    """Raised when a network description is inconsistent or unsupported."""


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True, frozen=False)


# --------------------------------------------------------------------------- buses


class Bus(_Model):
    """A node of the network."""

    id: str
    kv: float = Field(gt=0, description="Nominal line-to-line voltage in kV.")
    has_load: bool = Field(
        True,
        description=(
            "False for internal buses that supply no load, such as a BESS terminal. "
            "Used by the source-survival rule to decide whether a source still has "
            "something to supply after the fault is isolated."
        ),
    )
    fault_study: bool = Field(True, description="Include this bus as a fault location.")
    description: str = ""


# ------------------------------------------------------------------------ branches


class _BranchBase(_Model):
    id: str
    from_bus: str = Field(alias="from")
    to_bus: str = Field(alias="to")
    description: str = ""


class Cable(_BranchBase):
    """A cable or line with sequence impedances per km at 20 degC."""

    kind: Literal["cable"] = "cable"
    length_m: float = Field(gt=0)
    r1_ohm_per_km: float = Field(ge=0)
    x1_ohm_per_km: float = Field(ge=0)
    r0_ohm_per_km: float = Field(ge=0)
    x0_ohm_per_km: float = Field(ge=0)
    parallel: int = Field(1, ge=1, description="Number of identical circuits in parallel.")


_VG = re.compile(r"^(YN|Y|D|ZN|Z)(yn|y|d|zn|z)(\d{1,2})?$")


class Transformer(_BranchBase):
    """A two-winding transformer. ``from`` is the HV side, ``to`` is the LV side."""

    kind: Literal["transformer"] = "transformer"
    sn_kva: float = Field(gt=0)
    uk_pct: float = Field(gt=0, description="Short-circuit impedance in percent of rating.")
    x_r: float = Field(gt=0, description="X/R ratio of the short-circuit impedance.")
    vector_group: str = "Dyn11"
    z0_z1: float = Field(1.0, gt=0, description="Zero-sequence to positive-sequence ratio.")

    @field_validator("vector_group")
    @classmethod
    def _check_vg(cls, v: str) -> str:
        if not _VG.match(v):
            raise ValueError(f"unsupported vector group {v!r}; use forms like Dyn11, YNd1, Yyn0")
        return v

    @property
    def hv_winding(self) -> str:
        return _VG.match(self.vector_group).group(1)  # type: ignore[union-attr]

    @property
    def lv_winding(self) -> str:
        return _VG.match(self.vector_group).group(2)  # type: ignore[union-attr]

    @property
    def clock(self) -> int:
        g = _VG.match(self.vector_group).group(3)  # type: ignore[union-attr]
        return int(g) if g else 0


class Switch(_BranchBase):
    """A closed switch or busbar link with negligible impedance."""

    kind: Literal["switch"] = "switch"


Branch = Annotated[Cable | Transformer | Switch, Field(discriminator="kind")]

# ------------------------------------------------------------------------- sources


class OverloadCurve(_Model):
    """An inverter overload withstand curve.

    ``points`` are ``[current_pu, time_s]`` pairs with current in per unit of
    the inverter rated current. Time is how long the inverter can carry that
    current before it shuts down. Values between points are interpolated on
    log-log axes. Below the first point the inverter does not shut down. Above
    the last point the time of the last point applies, because the current
    limiter holds the current at the limit.
    """

    points: list[tuple[float, float]] = Field(min_length=1)
    time_tol: float = Field(0.0, ge=0, lt=1, description="Fractional tolerance on time.")

    @field_validator("points")
    @classmethod
    def _sorted(cls, pts: list[tuple[float, float]]) -> list[tuple[float, float]]:
        for i, (c, t) in enumerate(pts):
            if c <= 0 or t <= 0:
                raise ValueError("overload points must be positive")
            if i and c <= pts[i - 1][0]:
                raise ValueError("overload points must have increasing current")
            if i and t > pts[i - 1][1]:
                raise ValueError("overload times must not increase with current")
        return pts

    def survival_time(self, current_pu: float) -> float:
        """Nominal time in seconds before shutdown at ``current_pu`` (inf if none)."""
        pts = self.points
        if current_pu < pts[0][0] * (1 - 1e-9):
            return math.inf
        if current_pu >= pts[-1][0]:
            return pts[-1][1]
        for (c0, t0), (c1, t1) in itertools.pairwise(pts):
            if c0 <= current_pu <= c1:
                f = math.log(current_pu / c0) / math.log(c1 / c0)
                return math.exp(math.log(t0) + f * (math.log(t1) - math.log(t0)))
        return pts[-1][1]  # pragma: no cover

    def survival_time_min(self, current_pu: float) -> float:
        """Shortest time to shutdown, after the time tolerance."""
        return self.survival_time(current_pu) * (1.0 - self.time_tol)


class _SourceBase(_Model):
    id: str
    bus: str
    description: str = ""


class GridSource(_SourceBase):
    """A grid equivalent defined by its three-phase fault level at its bus."""

    kind: Literal["grid"] = "grid"
    sk_mva: float = Field(gt=0, description="Max-case three-phase fault level in MVA.")
    sk_min_mva: float | None = Field(None, gt=0, description="Min-case fault level in MVA.")
    x_r: float = Field(10.0, gt=0)
    z0_z1: float | None = Field(
        1.0, gt=0, description="Zero/positive impedance ratio. null means no zero-sequence path."
    )


class Genset(_SourceBase):
    """A synchronous generator modelled behind its subtransient reactance."""

    kind: Literal["genset"] = "genset"
    sn_kva: float = Field(gt=0)
    xd_pp: float = Field(gt=0, description="Subtransient reactance X''d in pu of rating.")
    x_r: float = Field(10.0, gt=0, description="X''d / Ra.")
    x2_pu: float | None = Field(None, gt=0, description="Negative-sequence reactance; default X''d.")
    x0_pu: float | None = Field(None, gt=0, description="Zero-sequence reactance; default X''d/2.")
    neutral_grounded: bool = True


class NegativeSequence(_Model):
    """Negative-sequence current policy of an inverter.

    * ``suppressed``: no negative-sequence current.
    * ``ieee2800``: I2 = gain * V2, leading V2 by ``angle_deg`` (IEEE 2800-style).
      ``gain`` is in pu current (inverter rating) per pu voltage.
    * ``aemo``: |I2| = ratio * |I1|, leading V2 by ``angle_deg`` (AEMO 2025
      discussion target of 20-50 percent).
    """

    policy: Literal["suppressed", "ieee2800", "aemo"] = "suppressed"
    gain: float = Field(2.0, ge=0)
    ratio: float = Field(0.3, ge=0, le=1)
    angle_deg: float = Field(90.0, ge=0, le=180)


class InverterSource(_SourceBase):
    """An inverter-based source: a voltage-dependent current source with a limit.

    Grid-forming units act as a voltage source behind ``virtual_impedance_pu``
    until the current reaches the limit, then as a current source at the limit.
    Grid-following units inject reactive current ``k_factor * (1 - |V1|)``
    (plus ``p_pre_pu`` active current) up to the limit. Inverters inject no
    zero-sequence current. Add a ``grounding`` element or an interface
    transformer to model a zero-sequence path.
    """

    kind: Literal["inverter"] = "inverter"
    control: Literal["grid_forming", "grid_following"]
    control_by_mode: dict[str, Literal["grid_forming", "grid_following"]] = Field(
        default_factory=dict
    )
    sn_kva: float | None = Field(None, gt=0)
    rated_a: float | None = Field(
        None, gt=0, description="Rated current at the bus voltage; overrides sn_kva."
    )
    current_limit_pu: float = Field(1.2, gt=0, description="Phase current limit in pu of rating.")
    current_limit_by_mode: dict[str, float] = Field(default_factory=dict)
    virtual_impedance_pu: tuple[float, float] = Field(
        (0.0, 0.15), description="Grid-forming source impedance (r, x) in pu of rating."
    )
    k_factor: float = Field(2.0, ge=0, description="Grid-following reactive current gain.")
    p_pre_pu: float = Field(0.0, ge=0, description="Grid-following active current during fault.")
    negative_sequence: NegativeSequence = Field(default_factory=NegativeSequence)
    overload_trip: OverloadCurve | None = None

    @model_validator(mode="after")
    def _rating(self) -> InverterSource:
        if self.sn_kva is None and self.rated_a is None:
            raise ValueError(f"inverter {self.id}: give sn_kva or rated_a")
        return self

    def rated_current_a(self, kv: float) -> float:
        if self.rated_a is not None:
            return self.rated_a
        return self.sn_kva / (math.sqrt(3) * kv)  # type: ignore[operator]

    def limit_pu(self, mode: str) -> float:
        return self.current_limit_by_mode.get(mode, self.current_limit_pu)

    def control_in(self, mode: str) -> str:
        return self.control_by_mode.get(mode, self.control)


Source = Annotated[GridSource | Genset | InverterSource, Field(discriminator="kind")]


class Grounding(_Model):
    """A zero-sequence path to earth at a bus, such as a zig-zag grounding transformer."""

    id: str
    bus: str
    r0_ohm: float = Field(ge=0)
    x0_ohm: float = Field(ge=0)
    description: str = ""


# ------------------------------------------------------------------------- devices


class _DeviceBase(_Model):
    id: str
    branch: str
    end: Literal["from", "to"] = "from"
    description: str = ""


class FuseGates(_Model):
    """Time-current gate currents in amps (IEC 60269-1 style).

    ``imin_10s``: no melting within 10 s below this current.
    ``imax_5s``: clearing within 5 s above this current.
    ``imin_0_1s`` and ``imax_0_1s``: the same at 0.1 s.
    """

    imin_10s: float = Field(gt=0)
    imax_5s: float = Field(gt=0)
    imin_0_1s: float = Field(gt=0)
    imax_0_1s: float = Field(gt=0)


class Fuse(_DeviceBase):
    """A generic gG fuse. The band comes from gate currents, not a maker's curve."""

    kind: Literal["fuse"] = "fuse"
    rating_a: float = Field(gt=0)
    gates: FuseGates | None = Field(None, description="Override the generic gate currents.")


class MCB(_DeviceBase):
    """A miniature circuit breaker with IEC 60898-1 thermal and magnetic bands."""

    kind: Literal["mcb"] = "mcb"
    rating_a: float = Field(gt=0)
    curve: Literal["B", "C", "D"]
    instantaneous_min_s: float = Field(0.003, gt=0)
    instantaneous_max_s: float = Field(
        0.1, gt=0, description="IEC 60898-1 bound is 0.1 s. Lower it only with maker data."
    )


class LSISettings(_Model):
    """One setting group of an electronic LSI(G) trip unit."""

    ir_a: float = Field(gt=0, description="Long-time pickup current in A.")
    tr_s: float = Field(gt=0, description="Long-time delay in s at 6 x Ir.")
    isd_x: float | None = Field(None, gt=0, description="Short-time pickup, multiple of Ir.")
    tsd_s: float = Field(0.1, gt=0, description="Short-time delay in s.")
    sd_i2t: bool = Field(False, description="Short-time I2t ramp below 10 x Ir.")
    ii_x: float | None = Field(None, gt=0, description="Instantaneous pickup, multiple of In.")
    ig_x: float | None = Field(None, gt=0, description="Ground pickup, multiple of In.")
    tg_s: float = Field(0.2, gt=0, description="Ground delay in s.")


class LSITolerances(_Model):
    """Tolerance bands of a generic electronic trip unit.

    Defaults are typical of electronic units. IEC 60947-2 allows +-20 percent
    on short-circuit release pickups; set ``sd_pickup`` and ``ii_pickup`` to
    0.2 to use that bound.
    """

    lt_pickup_band: tuple[float, float] = Field(
        (1.05, 1.20), description="Long-time pickup band as multiples of Ir."
    )
    time_minus: float = Field(0.2, ge=0, lt=1, description="Fractional minus tolerance on delays.")
    time_plus: float = Field(0.2, ge=0, description="Fractional plus tolerance on delays.")
    sd_pickup: float = Field(0.10, ge=0, lt=1)
    ii_pickup: float = Field(0.10, ge=0, lt=1)
    ig_pickup: float = Field(0.10, ge=0, lt=1)
    instantaneous_s: tuple[float, float] = Field(
        (0.01, 0.05), description="Fastest and slowest instantaneous clearing time."
    )


class TripUnit(_DeviceBase):
    """An MCCB or ACB with an electronic LSI(G) trip unit and named setting groups."""

    kind: Literal["mccb", "acb"]
    in_a: float = Field(gt=0, description="Frame or sensor rating In in A.")
    settings: dict[str, LSISettings] = Field(min_length=1)
    default_group: str | None = None
    tolerances: LSITolerances = Field(default_factory=LSITolerances)
    directional: Literal["forward", "reverse"] | None = Field(
        None,
        description=(
            "Schema 0.2. null: non-directional. forward: trips only when fault current "
            "flows from the device's bus into its branch. reverse: trips only when fault "
            "current flows out of the branch into the device's bus."
        ),
    )

    @model_validator(mode="after")
    def _default(self) -> TripUnit:
        if self.default_group is None:
            self.default_group = next(iter(self.settings))
        if self.default_group not in self.settings:
            raise ValueError(f"{self.id}: default_group {self.default_group!r} is not defined")
        return self

    def group_for(self, active: str | None) -> str:
        """The group this unit uses when ``active`` is the system-wide active group."""
        if active is not None and active in self.settings:
            return active
        return self.default_group  # type: ignore[return-value]


Device = Annotated[Fuse | MCB | TripUnit, Field(discriminator="kind")]

# --------------------------------------------------------------------- modes/study


class Mode(_Model):
    """An operating mode: which sources are in service and which branches are open."""

    id: str
    sources: list[str] = Field(description="Ids of in-service sources.")
    open: list[str] = Field(default_factory=list, description="Ids of open branches.")
    setting_group: str | None = Field(
        None, description="The setting group intended to be active in this mode."
    )
    description: str = ""


class Study(_Model):
    """Study parameters shared by all checks."""

    s_base_mva: float = Field(1.0, gt=0)
    c_max: float = Field(1.10, gt=0, description="IEC 60909-style voltage factor, max case.")
    c_min: float = Field(0.95, gt=0, description="IEC 60909-style voltage factor, min case.")
    cable_r_factor_min: float = Field(
        1.24, ge=1, description="Cable resistance multiplier in the min case (hot conductor)."
    )
    fault_resistance_ohm_max: float = Field(0.0, ge=0)
    fault_resistance_ohm_min: float = Field(0.0, ge=0)
    fault_types: list[Literal["3ph", "LL", "LG"]] = Field(default_factory=lambda: ["3ph", "LL", "LG"])
    selectivity_margin_s: float = Field(0.05, ge=0)
    instantaneous_zone_s: float = Field(
        0.1, ge=0,
        description=(
            "Below this time, time-current curves cannot prove or disprove selectivity "
            "(energy let-through decides). Overlaps there are reported as 'unproven'."
        ),
    )
    survival_margin_s: float = Field(0.05, ge=0)
    max_clearing_time_s: float = Field(5.0, gt=0)
    min_current_a: float = Field(1.0, gt=0, description="Currents below this count as zero.")
    direction_margin_deg: float = Field(
        10.0, ge=0, lt=90,
        description=(
            "Schema 0.2. A directional element decides forward or reverse only when the "
            "angle between its current and the fault current is more than this margin "
            "away from 90 degrees. Inside the margin its direction is 'unknown'."
        ),
    )


# ------------------------------------------------------------------------- network


class Network(_Model):
    """A complete Faultline network description."""

    schema_version: Literal["0.1", "0.2"] = SCHEMA_VERSION
    name: str
    description: str = ""
    frequency_hz: float = 50.0
    study: Study = Field(default_factory=Study)
    buses: list[Bus] = Field(min_length=1)
    branches: list[Branch] = Field(default_factory=list)
    sources: list[Source] = Field(min_length=1)
    grounding: list[Grounding] = Field(default_factory=list)
    devices: list[Device] = Field(default_factory=list)
    modes: list[Mode] = Field(min_length=1)
    assumptions: list[str] = Field(
        default_factory=list, description="Free-text labels for assumed parameters."
    )

    @model_validator(mode="after")
    def _validate(self) -> Network:
        ids: dict[str, str] = {}
        for group, items in (
            ("bus", self.buses),
            ("branch", self.branches),
            ("source", self.sources),
            ("grounding", self.grounding),
            ("device", self.devices),
        ):
            for it in items:
                if it.id in ids:
                    raise ValueError(f"duplicate id {it.id!r} ({ids[it.id]} and {group})")
                ids[it.id] = group
        mode_ids = [m.id for m in self.modes]
        if len(set(mode_ids)) != len(mode_ids):
            raise ValueError("duplicate mode id")
        buses = {b.id: b for b in self.buses}
        for br in self.branches:
            for end in (br.from_bus, br.to_bus):
                if end not in buses:
                    raise ValueError(f"branch {br.id}: unknown bus {end!r}")
            if br.from_bus == br.to_bus:
                raise ValueError(f"branch {br.id}: both ends on {br.from_bus}")
            if not isinstance(br, Transformer):
                kf, kt = buses[br.from_bus].kv, buses[br.to_bus].kv
                if abs(kf - kt) > 1e-6 * max(kf, kt):
                    raise ValueError(f"branch {br.id}: joins {kf} kV to {kt} kV; use a transformer")
        for s in self.sources:
            if s.bus not in buses:
                raise ValueError(f"source {s.id}: unknown bus {s.bus!r}")
        for g in self.grounding:
            if g.bus not in buses:
                raise ValueError(f"grounding {g.id}: unknown bus {g.bus!r}")
        branch_ids = {b.id for b in self.branches}
        for d in self.devices:
            if d.branch not in branch_ids:
                raise ValueError(f"device {d.id}: unknown branch {d.branch!r}")
        if self.schema_version == "0.1":
            for d in self.devices:
                if isinstance(d, TripUnit) and d.directional is not None:
                    raise ValueError(
                        f"device {d.id}: 'directional' needs schema_version 0.2")
        source_ids = {s.id for s in self.sources}
        for m in self.modes:
            for s in m.sources:
                if s not in source_ids:
                    raise ValueError(f"mode {m.id}: unknown source {s!r}")
            for b in m.open:
                if b not in branch_ids:
                    raise ValueError(f"mode {m.id}: unknown branch {b!r}")
        for s in self.sources:
            if isinstance(s, InverterSource):
                for key in (*s.control_by_mode, *s.current_limit_by_mode):
                    if key not in mode_ids:
                        raise ValueError(f"inverter {s.id}: unknown mode {key!r}")
        return self

    # ---- lookups
    def bus(self, bus_id: str) -> Bus:
        return self._index("buses")[bus_id]

    def branch(self, branch_id: str) -> Cable | Transformer | Switch:
        return self._index("branches")[branch_id]

    def source(self, source_id: str) -> GridSource | Genset | InverterSource:
        return self._index("sources")[source_id]

    def device(self, device_id: str) -> Fuse | MCB | TripUnit:
        return self._index("devices")[device_id]

    def mode(self, mode_id: str) -> Mode:
        for m in self.modes:
            if m.id == mode_id:
                return m
        raise KeyError(mode_id)

    def _index(self, attr: str) -> dict:
        return {x.id: x for x in getattr(self, attr)}

    def devices_on(self, branch_id: str) -> list[Fuse | MCB | TripUnit]:
        return [d for d in self.devices if d.branch == branch_id]

    def setting_groups(self) -> list[str]:
        """All setting-group names used by trip units or named by modes, sorted."""
        names: set[str] = set()
        for d in self.devices:
            if isinstance(d, TripUnit):
                names.update(d.settings)
        for m in self.modes:
            if m.setting_group:
                names.add(m.setting_group)
        return sorted(names)

    # ---- topology
    def closed_branches(self, mode_id: str) -> list[Cable | Transformer | Switch]:
        opened = set(self.mode(mode_id).open)
        return [b for b in self.branches if b.id not in opened]

    def adjacency(self, mode_id: str) -> dict[str, list[tuple[str, str]]]:
        """Bus -> list of (neighbour bus, branch id) over closed branches."""
        adj: dict[str, list[tuple[str, str]]] = {b.id: [] for b in self.buses}
        for br in self.closed_branches(mode_id):
            adj[br.from_bus].append((br.to_bus, br.id))
            adj[br.to_bus].append((br.from_bus, br.id))
        return adj

    def energised_buses(self, mode_id: str) -> list[str]:
        """Buses connected to at least one in-service source, in declaration order."""
        adj = self.adjacency(mode_id)
        seen: set[str] = set()
        for sid in self.mode(mode_id).sources:
            start = self.source(sid).bus
            if start in seen:
                continue
            seen.add(start)
            q = deque([start])
            while q:
                u = q.popleft()
                for v, _ in adj[u]:
                    if v not in seen:
                        seen.add(v)
                        q.append(v)
        return [b.id for b in self.buses if b.id in seen]

    def islands(self, mode_id: str) -> list[list[str]]:
        """Energised connected components of the mode."""
        adj = self.adjacency(mode_id)
        energised = set(self.energised_buses(mode_id))
        out: list[list[str]] = []
        seen: set[str] = set()
        for b in self.buses:
            if b.id not in energised or b.id in seen:
                continue
            comp, q = [b.id], deque([b.id])
            seen.add(b.id)
            while q:
                u = q.popleft()
                for v, _ in adj[u]:
                    if v not in seen:
                        seen.add(v)
                        comp.append(v)
                        q.append(v)
            out.append(comp)
        return out

    def is_voltage_forming(self, source_id: str, mode_id: str) -> bool:
        s = self.source(source_id)
        if isinstance(s, InverterSource):
            return s.control_in(mode_id) == "grid_forming"
        return True

    def check_mode(self, mode_id: str) -> None:
        """Raise ModelError if an energised island of the mode has no voltage-forming source."""
        mode = self.mode(mode_id)
        for comp in self.islands(mode_id):
            members = set(comp)
            formers = [
                s for s in mode.sources
                if self.source(s).bus in members and self.is_voltage_forming(s, mode_id)
            ]
            if not formers:
                raise ModelError(
                    f"mode {mode_id}: island {sorted(members)} has no grid, genset or "
                    "grid-forming inverter to set its voltage"
                )

    def path(self, mode_id: str, start: str, goal: str) -> list[tuple[str, str, str]] | None:
        """Branch path from bus ``start`` to bus ``goal`` as (branch, from_bus, to_bus) steps.

        Returns None if not connected. In a radial mode the path is unique.
        """
        adj = self.adjacency(mode_id)
        prev: dict[str, tuple[str, str] | None] = {start: None}
        q = deque([start])
        while q:
            u = q.popleft()
            if u == goal:
                break
            for v, br in adj[u]:
                if v not in prev:
                    prev[v] = (u, br)
                    q.append(v)
        if goal not in prev:
            return None
        steps: list[tuple[str, str, str]] = []
        node = goal
        while prev[node] is not None:
            u, br = prev[node]  # type: ignore[misc]
            steps.append((br, u, node))
            node = u
        steps.reverse()
        return steps

    def is_radial(self, mode_id: str) -> bool:
        energised = set(self.energised_buses(mode_id))
        edges = [b for b in self.closed_branches(mode_id) if b.from_bus in energised]
        return len(edges) == len(energised) - len(self.islands(mode_id))

    def to_dict(self) -> dict:
        return self.model_dump(by_alias=True, mode="json")


def network_from_dict(data: dict) -> Network:
    """Build and validate a Network from a plain dict (as parsed from YAML or JSON)."""
    if not isinstance(data, dict):
        raise ModelError("network description must be a mapping")
    version = str(data.get("schema_version", ""))
    if version not in SUPPORTED_SCHEMA_VERSIONS:
        raise ModelError(
            f"schema_version {version!r} is not supported; this Faultline reads "
            f"{', '.join(repr(v) for v in SUPPORTED_SCHEMA_VERSIONS)}"
        )
    data = dict(data, schema_version=version)
    try:
        net = Network.model_validate(data)
    except Exception as exc:  # pydantic ValidationError
        raise ModelError(str(exc)) from exc
    for m in net.modes:
        net.check_mode(m.id)
    return net


def load_network(path: str | Path) -> Network:
    """Load a network from a ``.yaml``, ``.yml`` or ``.json`` file."""
    p = Path(path)
    text = p.read_text(encoding="utf-8")
    data = json.loads(text) if p.suffix.lower() == ".json" else yaml.safe_load(text)
    return network_from_dict(data)
