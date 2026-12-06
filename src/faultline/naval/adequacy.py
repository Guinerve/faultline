"""Generator-loss adequacy: N-1 and N-2 against a prioritised load list.

For each line-up and each loss of ``k`` online generators the check answers
two questions.

Steady state. Can the surviving sets supply the vital load, and how much
semi-vital and non-vital load must be shed? Loads are supplied in priority
order (vital, semi-vital, non-vital), each class in file order. A load with
``min_kw`` can be power-limited instead of shed. A load that does not fit is
shed and the next one is tried.

Transient. The lost sets' share of the load lands on the survivors at once.
Within ``step_window_s`` only loads with ``shed_time_s <= step_window_s`` (for
example converter-fed propulsion and weapons) can be shed or limited; the
power management system may cut them to ``min_kw`` for the window and give
back what the survivors can take. Every other load is still connected. The
survivors fail if

* the step (load at the end of the window minus their pre-loss share) is
  larger than the sum of ``step_pu * rating_kw``, or
* the window load is larger than the sum of ``short_overload_pu * rating_kw``.

Either failure means the survivors may trip on under-frequency or overload
before the slow sheds act. That is the Type 45 pattern: a gas turbine trip
moves the load onto small diesel sets, which then trip.

Online sets share load in proportion to their rating. Governor and AVR
dynamics, frequency nadir, and motor re-acceleration are not modelled. The
step limits are generator parameters in the scenario, labelled with their
basis. This is a screening check, not a dynamic stability study.
"""

from __future__ import annotations

import itertools
from dataclasses import asdict, dataclass, field

from .scenario import PRIORITY_ORDER, Lineup, Plant

__all__ = ["SEVERITY", "LineupResult", "LossCase", "check_adequacy"]

SEVERITY = {
    "vital unsupplied": 0,
    "blackout risk": 1,
    "semi-vital shed": 2,
    "non-vital shed": 3,
    "ok": 4,
}


@dataclass
class LossCase:
    lineup: str
    lost: list[str]
    survivors: list[str]
    capacity_kw: float
    demand_kw: float
    vital_kw: float
    supplied_kw: dict[str, float]
    shed_kw: dict[str, float]
    vital_unsupplied_kw: float
    pre_share_kw: float
    window_load_kw: float
    step_kw: float
    step_limit_kw: float
    overload_limit_kw: float
    verdict: str
    message: str
    shed_by_class_kw: dict[str, float] = field(default_factory=dict)

    @property
    def passed(self) -> bool:
        return self.verdict not in ("vital unsupplied", "blackout risk")

    def to_dict(self) -> dict:
        d = asdict(self)
        d["passed"] = self.passed
        for k, v in list(d.items()):
            if isinstance(v, float):
                d[k] = round(v, 1)
        d["supplied_kw"] = {k: round(v, 1) for k, v in self.supplied_kw.items()}
        d["shed_kw"] = {k: round(v, 1) for k, v in self.shed_kw.items()}
        d["shed_by_class_kw"] = {k: round(v, 1) for k, v in self.shed_by_class_kw.items()}
        return d


@dataclass
class LineupResult:
    lineup: str
    generators: list[str]
    capacity_kw: float
    demand_kw: float
    intact_ok: bool
    cases: list[LossCase]

    def failures(self, k: int | None = None) -> list[LossCase]:
        return [c for c in self.cases if not c.passed and (k is None or len(c.lost) == k)]

    def to_dict(self) -> dict:
        return {
            "lineup": self.lineup, "generators": self.generators,
            "capacity_kw": round(self.capacity_kw, 1), "demand_kw": round(self.demand_kw, 1),
            "intact_ok": self.intact_ok, "cases": [c.to_dict() for c in self.cases],
        }


def _allocate(plant: Plant, demand: dict[str, float], capacity: float) -> tuple[dict, dict, float]:
    """Supply loads in priority order. Return (supplied, shed, vital_unsupplied)."""
    order = sorted(plant.loads, key=lambda ld: PRIORITY_ORDER[ld.priority])
    supplied: dict[str, float] = {}
    shed: dict[str, float] = {}
    left = capacity
    vital_short = 0.0
    for ld in order:
        want = demand[ld.id]
        if want <= 0:
            supplied[ld.id] = 0.0
            continue
        if ld.priority == "vital":
            give = min(want, max(left, 0.0))
            vital_short += want - give
        elif want <= left + 1e-9:
            give = want
        elif ld.min_kw > 0 and min(ld.min_kw, want) <= left + 1e-9:
            give = max(min(left, want), min(ld.min_kw, want))
        else:
            give = 0.0
        supplied[ld.id] = give
        if want - give > 1e-9:
            shed[ld.id] = want - give
        left -= give
    return supplied, shed, vital_short


def _case(plant: Plant, lineup: Lineup, lost: tuple[str, ...]) -> LossCase:
    st = plant.study
    online = [plant.generator(g) for g in lineup.generators]
    surv = [g for g in online if g.id not in lost]
    demand = plant.demand(lineup)
    total = sum(demand.values())
    vital = sum(demand[ld.id] for ld in plant.loads if ld.priority == "vital")
    cap_online = sum(g.rating_kw for g in online)
    cap = sum(g.rating_kw for g in surv) * st.max_loading_pu
    supplied, shed, vital_short = _allocate(plant, demand, cap)
    pre_share = total * (sum(g.rating_kw for g in surv) / cap_online) if cap_online else 0.0

    # load still connected at the end of the step window: slow loads at their
    # demand; fast (converter-fed) loads cut to their minimum if the survivors
    # need it, up to their steady allocation if there is room.
    step_lim = sum(g.step_pu * g.rating_kw for g in surv)
    over_lim = sum(g.short_overload_pu * g.rating_kw for g in surv)
    base = 0.0
    fast_room = 0.0
    for ld in plant.loads:
        fast = ld.shed_time_s is not None and ld.shed_time_s <= st.step_window_s
        if fast:
            lo = min(ld.min_kw, supplied[ld.id])
            base += lo
            fast_room += supplied[ld.id] - lo
        else:
            base += demand[ld.id]
    ceiling = min(over_lim, pre_share + step_lim)
    window = base + min(fast_room, max(0.0, ceiling - base))
    step = window - pre_share

    by_class: dict[str, float] = {}
    for ld in plant.loads:
        if ld.id in shed:
            by_class[ld.priority] = by_class.get(ld.priority, 0.0) + shed[ld.id]

    lost_s = "+".join(lost)
    if not surv:
        verdict, msg = "vital unsupplied", f"losing {lost_s} leaves no generator online"
    elif vital_short > 1e-6:
        verdict = "vital unsupplied"
        msg = (f"after losing {lost_s}, {', '.join(g.id for g in surv)} can supply "
               f"{cap:.0f} kW; vital load is {vital:.0f} kW, so {vital_short:.0f} kW of vital "
               "load is lost")
    elif step > step_lim + 1e-6 or window > over_lim + 1e-6:
        verdict = "blackout risk"
        why = []
        if step > step_lim + 1e-6:
            why.append(f"a {step:.0f} kW load step against an acceptance of {step_lim:.0f} kW")
        if window > over_lim + 1e-6:
            why.append(f"{window:.0f} kW connected against a short-time limit of {over_lim:.0f} kW")
        msg = (f"after losing {lost_s}, the survivors ({', '.join(g.id for g in surv)}) see "
               f"{' and '.join(why)} before the slow sheds act ({st.step_window_s} s window); "
               "they may trip and take the vital load with them")
    elif by_class.get("semi_vital", 0) > 0:
        verdict = "semi-vital shed"
        msg = (f"after losing {lost_s}, vital load is held; {by_class['semi_vital']:.0f} kW "
               f"semi-vital and {by_class.get('non_vital', 0):.0f} kW non-vital load is shed or "
               "limited")
    elif by_class.get("non_vital", 0) > 0:
        verdict = "non-vital shed"
        msg = f"after losing {lost_s}, {by_class['non_vital']:.0f} kW non-vital load is shed"
    else:
        verdict, msg = "ok", f"after losing {lost_s}, all load is supplied"
    return LossCase(
        lineup=lineup.id, lost=list(lost), survivors=[g.id for g in surv], capacity_kw=cap,
        demand_kw=total, vital_kw=vital, supplied_kw=supplied, shed_kw=shed,
        vital_unsupplied_kw=vital_short if surv else vital, pre_share_kw=pre_share,
        window_load_kw=window, step_kw=step, step_limit_kw=step_lim, overload_limit_kw=over_lim,
        verdict=verdict, message=msg, shed_by_class_kw=by_class,
    )


def check_adequacy(plant: Plant, lineups: list[str] | None = None) -> list[LineupResult]:
    """Run N-k generator-loss cases for every line-up (k from ``plant.study.n_minus``)."""
    out = []
    for u in plant.lineups:
        if lineups and u.id not in lineups:
            continue
        demand = plant.demand(u)
        cap = sum(plant.generator(g).rating_kw for g in u.generators) * plant.study.max_loading_pu
        cases = []
        for k in plant.study.n_minus:
            if k < 1 or k > len(u.generators):
                continue
            for lost in itertools.combinations(u.generators, k):
                cases.append(_case(plant, u, lost))
        cases.sort(key=lambda c: (len(c.lost), SEVERITY[c.verdict], c.lost))
        out.append(LineupResult(u.id, list(u.generators), cap, sum(demand.values()),
                                sum(demand.values()) <= cap + 1e-9, cases))
    return out
