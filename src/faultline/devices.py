"""Generic time-current characteristics that return trip-time intervals.

Every curve answers one question: for this current, what is the fastest and
the slowest time in which the device can trip? The answer is an
:class:`Interval` ``[t_min, t_max]`` in seconds. ``t_min = inf`` means the
device cannot trip. ``t_max = inf`` means the device might not trip.

All curves are generic and parameterised from public standards' device
classes. None of them is any manufacturer's product curve:

* MCB: IEC 60898-1 conventional currents and B, C, D magnetic bands.
* Fuse: gG band through IEC 60269-1 style gate currents. The default gate
  table is an approximation and should be checked against the standard.
* MCCB/ACB: a generic electronic LSI(G) trip unit in the style of
  IEC 60947-2, with pickup and time tolerances.
"""

from __future__ import annotations

import itertools
import math
from dataclasses import dataclass

from .model import MCB, Fuse, FuseGates, LSISettings, TripUnit

INF = math.inf

__all__ = [
    "GENERIC_LABEL",
    "INF",
    "Curve",
    "FuseCurve",
    "Interval",
    "LSICurve",
    "MCBCurve",
    "curve_for",
]

GENERIC_LABEL = "generic curve from a public standard's device class, not a product curve"


@dataclass(frozen=True)
class Interval:
    """Trip-time interval in seconds."""

    t_min: float
    t_max: float

    @property
    def may_trip(self) -> bool:
        return math.isfinite(self.t_min)

    @property
    def sure_trip(self) -> bool:
        return math.isfinite(self.t_max)

    def as_tuple(self) -> tuple[float, float]:
        return (self.t_min, self.t_max)


NO_TRIP = Interval(INF, INF)


class Curve:
    """Base class. ``interval(i_phase_a, i_residual_a)`` returns an Interval."""

    label = GENERIC_LABEL

    def interval(self, i_phase_a: float, i_residual_a: float = 0.0) -> Interval:
        raise NotImplementedError


def _combine(*intervals: Interval) -> Interval:
    """A breaker trips when its first element trips."""
    if not intervals:
        return NO_TRIP
    return Interval(min(i.t_min for i in intervals), min(i.t_max for i in intervals))


# ----------------------------------------------------------------------------- MCB

# IEC 60898-1 instantaneous (magnetic) bands as multiples of In.
_MCB_MAGNETIC = {"B": (3.0, 5.0), "C": (5.0, 10.0), "D": (10.0, 20.0)}
_I_NT = 1.13  # conventional non-tripping current (no trip within 1 h)
_I_T = 1.45  # conventional tripping current (trip within 1 h)
_I_255 = 2.55  # trip between 1 s and 60 s (In <= 32 A) or 120 s (In > 32 A)


def _thermal_coeffs(rating_a: float) -> tuple[float, float, float]:
    """Coefficients of t = A / (m^2 - m0^2) for the slow edge, and A for the fast edge.

    The fast edge has its asymptote at 1.13 In and passes through 1 s at 2.55 In.
    The slow edge passes through 3600 s at 1.45 In and 60 s or 120 s at 2.55 In.
    """
    a_fast = 1.0 * (_I_255**2 - _I_NT**2)
    t_slow = 60.0 if rating_a <= 32 else 120.0
    m0_sq = (3600.0 * _I_T**2 - t_slow * _I_255**2) / (3600.0 - t_slow)
    a_slow = 3600.0 * (_I_T**2 - m0_sq)
    return a_fast, a_slow, m0_sq


class MCBCurve(Curve):
    """IEC 60898-1 band for a Type B, C or D miniature circuit breaker."""

    def __init__(self, rating_a: float, curve: str, inst_min_s: float = 0.003,
                 inst_max_s: float = 0.1) -> None:
        if curve not in _MCB_MAGNETIC:
            raise ValueError(f"unknown MCB curve {curve!r}")
        self.rating_a = rating_a
        self.curve = curve
        self.inst_min_s = inst_min_s
        self.inst_max_s = inst_max_s
        self._a_fast, self._a_slow, self._m0_sq = _thermal_coeffs(rating_a)

    def thermal(self, m: float) -> Interval:
        t_min = self._a_fast / (m * m - _I_NT**2) if m > _I_NT else INF
        t_max = self._a_slow / (m * m - self._m0_sq) if m * m > self._m0_sq else INF
        return Interval(t_min, t_max)

    def interval(self, i_phase_a: float, i_residual_a: float = 0.0) -> Interval:
        m = i_phase_a / self.rating_a
        lo, hi = _MCB_MAGNETIC[self.curve]
        th = self.thermal(m)
        if m >= hi:
            return Interval(self.inst_min_s, max(self.inst_min_s, min(self.inst_max_s, th.t_max)))
        if m >= lo:
            # The magnetic release may trip at once, or not at all (thermal then trips).
            return Interval(self.inst_min_s, max(self.inst_min_s, th.t_max))
        # Below the magnetic band the standard requires t >= 0.1 s.
        return Interval(max(th.t_min, 0.1), th.t_max)


# ---------------------------------------------------------------------------- fuse

# Approximate IEC 60269-1 gG gate currents in A: rating -> (Imin 10 s, Imax 5 s,
# Imin 0.1 s, Imax 0.1 s). Reproduced from widely published tables; check
# against the standard before relying on them.
GG_GATES: dict[float, tuple[float, float, float, float]] = {
    16: (33, 65, 85, 150),
    20: (42, 85, 110, 200),
    25: (52, 110, 150, 260),
    32: (75, 150, 200, 350),
    40: (95, 190, 260, 450),
    50: (125, 250, 350, 610),
    63: (160, 320, 450, 820),
    80: (215, 425, 610, 1100),
    100: (290, 580, 820, 1450),
    125: (355, 715, 1100, 1910),
    160: (460, 950, 1450, 2590),
    200: (610, 1250, 1910, 3420),
    250: (750, 1650, 2590, 4500),
    315: (1050, 2200, 3420, 6000),
    400: (1420, 2840, 4500, 8060),
    500: (1780, 3800, 6000, 10600),
    630: (2200, 5100, 8060, 14140),
}


def generic_gg_gates(rating_a: float) -> FuseGates:
    """Gate currents for a gG fuse. Off-table ratings scale from the nearest rating."""
    ratings = sorted(GG_GATES)
    if rating_a in GG_GATES:
        g = GG_GATES[rating_a]
    else:
        nearest = min(ratings, key=lambda r: abs(math.log(r / rating_a)))
        g = tuple(x * rating_a / nearest for x in GG_GATES[nearest])
    return FuseGates(imin_10s=g[0], imax_5s=g[1], imin_0_1s=g[2], imax_0_1s=g[3])


def _conventional(rating_a: float) -> tuple[float, float, float]:
    """IEC 60269-1 gG conventional non-fusing and fusing currents, and time."""
    if rating_a < 16:
        inf_, if_ = 1.25 * rating_a, 1.9 * rating_a
    else:
        inf_, if_ = 1.25 * rating_a, 1.6 * rating_a
    if rating_a <= 63:
        t = 3600.0
    elif rating_a <= 160:
        t = 7200.0
    elif rating_a <= 400:
        t = 10800.0
    else:
        t = 14400.0
    return inf_, if_, t


def _loglog(points: list[tuple[float, float]], i: float, floor: float) -> float:
    """Interpolate t(I) on log-log axes; inf below the first point; I^2 t above the last."""
    if i < points[0][0]:
        return INF
    for (i0, t0), (i1, t1) in itertools.pairwise(points):
        if i0 <= i <= i1:
            f = math.log(i / i0) / math.log(i1 / i0)
            return math.exp(math.log(t0) + f * (math.log(t1) - math.log(t0)))
    i_last, t_last = points[-1]
    return max(floor, t_last * (i_last / i) ** 2)


class FuseCurve(Curve):
    """Generic gG fuse band through conventional currents and gate currents."""

    def __init__(self, rating_a: float, gates: FuseGates | None = None) -> None:
        self.rating_a = rating_a
        self.gates = gates or generic_gg_gates(rating_a)
        inf_, if_, t_conv = _conventional(rating_a)
        g = self.gates
        self._min_pts = [(inf_, t_conv), (g.imin_10s, 10.0), (g.imin_0_1s, 0.1)]
        self._max_pts = [(if_, t_conv), (g.imax_5s, 5.0), (g.imax_0_1s, 0.1)]

    def interval(self, i_phase_a: float, i_residual_a: float = 0.0) -> Interval:
        t_min = _loglog(self._min_pts, i_phase_a, floor=0.001)
        t_max = _loglog(self._max_pts, i_phase_a, floor=0.004)
        if math.isfinite(t_max):
            t_min = min(t_min, t_max)
        return Interval(t_min, t_max)


# ----------------------------------------------------------------------------- LSI


class LSICurve(Curve):
    """Generic electronic LSI(G) trip unit for one setting group.

    * L: t = tr * 36 / (I/Ir)^2 (I2t, tr defined at 6 x Ir) above the pickup band.
    * S: definite time tsd above Isd, or tsd * (10 Ir / I)^2 (not below tsd) when
      ``sd_i2t`` is on.
    * I: clearing between the two ``instantaneous_s`` times above Ii.
    * G: definite time tg on residual current above Ig.

    Each element has a pickup band from its tolerance. Below the band it cannot
    trip, inside the band it might, above the band it will.
    """

    def __init__(self, unit: TripUnit, group: str) -> None:
        self.unit = unit
        self.group = group
        self.s: LSISettings = unit.settings[group]
        self.tol = unit.tolerances

    def _lt(self, i: float) -> Interval:
        s, tol = self.s, self.tol
        lo, hi = (k * s.ir_a for k in tol.lt_pickup_band)
        if i < lo:
            return NO_TRIP
        nominal = s.tr_s * 36.0 / (i / s.ir_a) ** 2
        t_min = nominal * (1 - tol.time_minus)
        t_max = nominal * (1 + tol.time_plus) if i >= hi else INF
        return Interval(t_min, t_max)

    def _st(self, i: float) -> Interval:
        s, tol = self.s, self.tol
        if s.isd_x is None:
            return NO_TRIP
        pick = s.isd_x * s.ir_a
        lo, hi = pick * (1 - tol.sd_pickup), pick * (1 + tol.sd_pickup)
        if i < lo:
            return NO_TRIP
        nominal = s.tsd_s
        if s.sd_i2t and i < 10 * s.ir_a:
            nominal = max(s.tsd_s, s.tsd_s * (10 * s.ir_a / i) ** 2)
        t_min = nominal * (1 - tol.time_minus)
        t_max = nominal * (1 + tol.time_plus) if i >= hi else INF
        return Interval(t_min, t_max)

    def _inst(self, i: float) -> Interval:
        s, tol = self.s, self.tol
        if s.ii_x is None:
            return NO_TRIP
        pick = s.ii_x * self.unit.in_a
        lo, hi = pick * (1 - tol.ii_pickup), pick * (1 + tol.ii_pickup)
        if i < lo:
            return NO_TRIP
        t_lo, t_hi = tol.instantaneous_s
        return Interval(t_lo, t_hi if i >= hi else INF)

    def _gnd(self, ir: float) -> Interval:
        s, tol = self.s, self.tol
        if s.ig_x is None:
            return NO_TRIP
        pick = s.ig_x * self.unit.in_a
        lo, hi = pick * (1 - tol.ig_pickup), pick * (1 + tol.ig_pickup)
        if ir < lo:
            return NO_TRIP
        t_min = s.tg_s * (1 - tol.time_minus)
        t_max = s.tg_s * (1 + tol.time_plus) if ir >= hi else INF
        return Interval(t_min, t_max)

    def interval(self, i_phase_a: float, i_residual_a: float = 0.0) -> Interval:
        return _combine(
            self._lt(i_phase_a), self._st(i_phase_a), self._inst(i_phase_a),
            self._gnd(i_residual_a),
        )


def curve_for(device: Fuse | MCB | TripUnit, active_group: str | None = None) -> Curve:
    """Return the curve of ``device`` when ``active_group`` is the system-wide group.

    Devices without setting groups ignore ``active_group``. A trip unit that has
    no group of that name uses its default group.
    """
    if isinstance(device, MCB):
        return MCBCurve(device.rating_a, device.curve, device.instantaneous_min_s,
                        device.instantaneous_max_s)
    if isinstance(device, Fuse):
        return FuseCurve(device.rating_a, device.gates)
    if isinstance(device, TripUnit):
        return LSICurve(device, device.group_for(active_group))
    raise TypeError(f"no curve for {type(device).__name__}")
