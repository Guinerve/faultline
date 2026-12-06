"""Naval scenario file: plant, load list, pulse loads, AC network and DC zone.

A naval scenario is a YAML or JSON file with ``kind: naval_scenario``. It
holds:

* ``references``: the public sources that numbers cite, by key.
* ``plant``: generators, a load list with priority classes, and line-ups
  (which generators are online and what each load draws).
* ``pulse``: pulse loads (for example a laser), the MIL-STD-1399-300 limits
  and the energy-magazine options.
* ``network``: an optional Faultline AC network (schema 0.2) for the
  protection checks, for example a zonal bus with bus-ties.
* ``dc``: an optional DC zone (see :mod:`faultline.dc`).

Every generator, load and pulse load must carry a ``basis`` string. It says
whether the number is a public proxy (and from which reference) or an
assumption. The report copies these labels. Nothing in a scenario is
program data.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, PrivateAttr, model_validator

from ..model import ModelError, Network, network_from_dict

__all__ = [
    "Generator",
    "LimitSpec",
    "Lineup",
    "Load",
    "MagazineSpec",
    "NavalScenario",
    "PlantStudy",
    "PulseLoad",
    "PulseSection",
    "ShotProfile",
    "load_scenario",
    "scenario_from_dict",
]

Priority = Literal["vital", "semi_vital", "non_vital"]
PRIORITY_ORDER: dict[str, int] = {"vital": 0, "semi_vital": 1, "non_vital": 2}


class _M(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


def _need_basis(v: str) -> str:
    if not v or not v.strip():
        raise ValueError("give a basis: 'public proxy: <reference>' or 'assumption: <why>'")
    return v


Basis = Annotated[str, AfterValidator(_need_basis)]


class Generator(_M):
    """A prime mover and alternator."""

    id: str
    kind: Literal["gas_turbine", "diesel", "other"]
    rating_kw: float = Field(gt=0, description="Continuous electrical output in kW.")
    pf: float = Field(0.8, gt=0, le=1, description="Rated power factor; kVA = kW / pf.")
    step_pu: float = Field(
        0.35, gt=0, le=1,
        description="Largest sudden load step the set can accept, in pu of rating_kw.",
    )
    short_overload_pu: float = Field(
        1.1, ge=1, description="Load the set carries for the step window without tripping.",
    )
    basis: Basis
    description: str = ""

    @property
    def rating_kva(self) -> float:
        return self.rating_kw / self.pf


class Load(_M):
    """One entry of the load list."""

    id: str
    priority: Priority
    kw: float = Field(ge=0, description="Default demand in kW (line-ups may override).")
    min_kw: float = Field(
        0.0, ge=0,
        description="A converter-fed load can be power-limited down to this level instead "
                    "of being shed (for example propulsion at steerage-way power).",
    )
    shed_time_s: float | None = Field(
        2.0, ge=0,
        description="Time for the power management system to shed or limit this load. "
                    "null: never shed (vital loads).",
    )
    basis: Basis
    description: str = ""

    @model_validator(mode="after")
    def _vital(self) -> Load:
        if self.priority == "vital" and self.shed_time_s is not None:
            self.shed_time_s = None
        return self


class Lineup(_M):
    """An operating line-up: online generators and load demand."""

    id: str
    generators: list[str] = Field(min_length=1)
    demand: dict[str, float] = Field(
        default_factory=dict, description="Load id -> kW for this line-up (overrides kw).",
    )
    description: str = ""


class PlantStudy(_M):
    n_minus: list[int] = Field(default_factory=lambda: [1, 2])
    step_window_s: float = Field(
        0.5, gt=0,
        description="Time the surviving sets must ride the load step before slow sheds act.",
    )
    max_loading_pu: float = Field(1.0, gt=0, le=1.2)


class Plant(_M):
    frequency_hz: float = 60.0
    generators: list[Generator] = Field(min_length=1)
    loads: list[Load] = Field(min_length=1)
    lineups: list[Lineup] = Field(min_length=1)
    study: PlantStudy = Field(default_factory=PlantStudy)

    @model_validator(mode="after")
    def _ids(self) -> Plant:
        gids = [g.id for g in self.generators]
        lids = [ld.id for ld in self.loads]
        for name, ids in (("generator", gids), ("load", lids), ("lineup", [u.id for u in self.lineups])):
            if len(set(ids)) != len(ids):
                raise ValueError(f"duplicate {name} id")
        for u in self.lineups:
            for g in u.generators:
                if g not in gids:
                    raise ValueError(f"lineup {u.id}: unknown generator {g!r}")
            for k in u.demand:
                if k not in lids:
                    raise ValueError(f"lineup {u.id}: unknown load {k!r}")
        return self

    def generator(self, gid: str) -> Generator:
        return {g.id: g for g in self.generators}[gid]

    def demand(self, lineup: Lineup) -> dict[str, float]:
        return {ld.id: lineup.demand.get(ld.id, ld.kw) for ld in self.loads}


class ShotProfile(_M):
    """A repeated firing pattern: ``shots`` shots of ``on_s`` with ``off_s`` gaps."""

    shots: int = Field(ge=1)
    on_s: float = Field(gt=0)
    off_s: float = Field(ge=0)
    start_s: float = Field(2.0, ge=0, description="Standby time before the first shot.")
    tail_s: float = Field(10.0, ge=0, description="Standby time after the last shot.")


class PulseLoad(_M):
    """A pulsed load such as a laser weapon, described by its electrical draw."""

    id: str
    optical_kw: float | None = Field(None, gt=0, description="Beam power class, if a laser.")
    wall_plug_efficiency: float | None = Field(None, gt=0, le=1)
    electrical_kw: float | None = Field(
        None, gt=0, description="Electrical draw while firing; default optical / efficiency.",
    )
    standby_kw: float = Field(0.0, ge=0)
    pf: float = Field(1.0, gt=0, le=1)
    profile: ShotProfile | None = None
    steps: list[tuple[float, float, float]] | None = Field(
        None, description="Explicit profile: [t_start_s, t_end_s, kW] steps.",
    )
    basis: Basis

    @model_validator(mode="after")
    def _power(self) -> PulseLoad:
        if self.electrical_kw is None:
            if self.optical_kw is None or self.wall_plug_efficiency is None:
                raise ValueError(f"pulse load {self.id}: give electrical_kw, or optical_kw "
                                 "and wall_plug_efficiency")
            self.electrical_kw = self.optical_kw / self.wall_plug_efficiency
        if (self.profile is None) == (self.steps is None):
            raise ValueError(f"pulse load {self.id}: give exactly one of profile or steps")
        return self

    def step_list(self) -> list[tuple[float, float, float]]:
        """The profile as [t_start, t_end, kW] steps that cover the whole time span."""
        if self.steps is not None:
            return [tuple(s) for s in self.steps]  # type: ignore[misc]
        p = self.profile
        assert p is not None
        out: list[tuple[float, float, float]] = []
        t = 0.0
        if p.start_s > 0:
            out.append((0.0, p.start_s, self.standby_kw))
            t = p.start_s
        for k in range(p.shots):
            out.append((t, t + p.on_s, self.electrical_kw))  # type: ignore[arg-type]
            t += p.on_s
            gap = p.off_s if k < p.shots - 1 else p.tail_s
            if gap > 0:
                out.append((t, t + gap, self.standby_kw))
                t += gap
        return out


class LimitSpec(_M):
    """MIL-STD-1399-300 limits. See ``faultline.naval.pulse.LIMIT_SOURCES`` for status."""

    ramp_pu_per_s: float = 0.30
    ramp_window_s: float = 1.0
    deviation_kw: float = 50.0
    deviation_window_s: float = 1.0
    applies_min_kw: float = 100.0
    applies_max_kw: float = 2000.0
    pulse_min_cycles: float = 1.0
    pulse_max_s: float = 10.0
    infrequent_period_s: float = 120.0


class MagazineSpec(_M):
    """Energy-magazine control and storage options."""

    efficiency: float = Field(0.95, gt=0, le=1, description="One-way DC/DC efficiency.")
    sc_usable_fraction: float = Field(
        0.75, gt=0, le=1, description="Supercapacitor energy between V and V/2 is 75%.",
    )
    battery_usable_fraction: float = Field(0.6, gt=0, le=1)
    battery_c_rate_max: float = Field(10.0, gt=0, description="Max discharge power / energy, 1/h.")
    margin: float = Field(0.10, ge=0, description="Sizing margin on energy and power.")
    tau_min_s: float = Field(0.02, gt=0)
    tau_max_s: float = Field(30.0, gt=0)
    tau_points: int = Field(60, ge=5)
    dt_s: float = Field(0.002, gt=0)


class PulseSection(_M):
    supply_kva: float = Field(
        gt=0, description="Rating of the source that feeds the pulse load (ramp-limit base).",
    )
    supply_basis: Basis
    loads: list[PulseLoad] = Field(min_length=1)
    limits: LimitSpec = Field(default_factory=LimitSpec)
    magazine: MagazineSpec = Field(default_factory=MagazineSpec)


class NavalScenario(_M):
    schema_version: Literal["0.2"] = "0.2"
    kind: Literal["naval_scenario"] = "naval_scenario"
    name: str
    description: str = ""
    disclaimer: str = ""
    references: dict[str, str] = Field(default_factory=dict)
    plant: Plant | None = None
    pulse: PulseSection | None = None
    network: dict | None = None
    dc: dict | None = None
    assumptions: list[str] = Field(default_factory=list)

    _net: Network | None = PrivateAttr(default=None)

    def ac_network(self) -> Network | None:
        if self.network is None:
            return None
        if self._net is None:
            self._net = network_from_dict(self.network)
        return self._net

    def dc_system(self):
        from ..dc import dc_system_from_dict

        return None if self.dc is None else dc_system_from_dict(self.dc)


def scenario_from_dict(data: dict) -> NavalScenario:
    if not isinstance(data, dict) or data.get("kind") != "naval_scenario":
        raise ModelError("a naval scenario needs 'kind: naval_scenario'")
    if str(data.get("schema_version", "")) != "0.2":
        raise ModelError("a naval scenario needs schema_version '0.2'")
    try:
        sc = NavalScenario.model_validate(data)
    except Exception as exc:  # pydantic ValidationError
        raise ModelError(str(exc)) from exc
    sc.ac_network()  # validate the embedded network now
    if sc.dc is not None:
        sc.dc_system()
    return sc


def load_scenario(path: str | Path) -> NavalScenario:
    p = Path(path)
    text = p.read_text(encoding="utf-8")
    data = json.loads(text) if p.suffix.lower() == ".json" else yaml.safe_load(text)
    return scenario_from_dict(data)
