"""MIL-STD-1399-300 pulse and ramp checks, and energy-magazine sizing.

Limits and their status (see :data:`LIMIT_SOURCES`):

* Pulse definition (MIL-STD-1399-300B): an excursion of power that lasts
  longer than one cycle at nominal frequency and less than 10 s. The pulse
  magnitude is the average power during the pulse minus the average power
  over the same interval just before it.
* Ramp (MIL-STD-1399-300B): ramp loading is limited to an average of 30 % of
  the source rating in kVA per second. The averaging window is not stated in
  the sources we hold; Faultline uses 1 s and labels it an assumption.
* Pulsed-power deviation (MIL-STD-1399-300 Part 1, 2018 revision, as quoted
  by Oriti et al. 2023): for user equipment whose peak power is above 100 kW
  and below 2 MW, the real power must stay within +-50 kW of its centred 1 s
  rolling average. A load that pulses at most once every 120 s is
  "infrequent"; otherwise it is "repetitive".

The energy magazine follows the control in Oriti et al. 2023: the AC side
draws a first-order low-pass filtered copy of the pulse-load power
(``P_source = alpha / (s + alpha) * P_load``) and the storage converter
supplies the difference. Sizing searches the filter time constant
``tau = 1 / alpha``. A smaller tau needs less storage, so the smallest tau
that meets every limit gives the smallest magazine.

Average-value model: no switching, no converter losses other than a fixed
one-way efficiency, no DC-bus voltage dynamics. Power is in kW, time in s.
"""

from __future__ import annotations

import itertools
import math
from dataclasses import asdict, dataclass, field

import numpy as np

from .scenario import LimitSpec, MagazineSpec, PulseLoad

__all__ = [
    "LIMIT_SOURCES",
    "ComplianceResult",
    "MagazineResult",
    "Pulse",
    "centred_average",
    "check_compliance",
    "classify_pulses",
    "lowpass",
    "magazine_response",
    "sample_steps",
    "size_magazine",
]

LIMIT_SOURCES: dict[str, dict[str, str]] = {
    "pulse_window": {
        "limit": "a pulse lasts longer than 1 cycle and less than 10 s",
        "source": "MIL-STD-1399-300B, as quoted in the research notes (waru.edu mirror)",
        "status": "not re-read: the mirror was behind a bot check during this build",
    },
    "ramp": {
        "limit": "ramp loading limited to an average of 30 % of source kVA rating per second",
        "source": "MIL-STD-1399-300B, as quoted in the research notes (waru.edu mirror)",
        "status": "not re-read: the mirror was behind a bot check during this build",
    },
    "ramp_window": {
        "limit": "the 30 %/s average is taken over a 1 s window",
        "source": "none",
        "status": "assumption: the window is not stated in the sources held",
    },
    "deviation": {
        "limit": "real power within +-50 kW of its centred 1 s rolling average",
        "source": "MIL-STD-1399-300 Part 1 (2018), quoted by Oriti et al. 2023, "
                  "doi:10.1109/OJIA.2023.3307414 (read in full, CC BY)",
        "status": "secondary: confirmed in a peer-reviewed paper, standard text not read",
    },
    "applicability": {
        "limit": "the deviation limit applies to loads above 100 kW and below 2 MW peak",
        "source": "as for 'deviation'",
        "status": "secondary: confirmed in a peer-reviewed paper, standard text not read",
    },
    "infrequent": {
        "limit": "infrequent pulses occur no more than once every 120 s",
        "source": "as for 'deviation'",
        "status": "secondary: confirmed in a peer-reviewed paper, standard text not read",
    },
}


def sample_steps(steps: list[tuple[float, float, float]], dt: float) -> tuple[np.ndarray, np.ndarray]:
    """Sample a step profile at ``dt``. Returns (t, p)."""
    t_end = max(s[1] for s in steps)
    n = round(t_end / dt)
    t = np.arange(n) * dt
    p = np.zeros(n)
    for a, b, v in steps:
        i0, i1 = round(a / dt), round(b / dt)
        p[i0:i1] = v
    return t, p


def centred_average(p: np.ndarray, dt: float, window_s: float = 1.0) -> np.ndarray:
    """Centred rolling average over ``window_s`` (shortened at the ends of the record)."""
    half = round(window_s / 2 / dt)
    c = np.concatenate([[0.0], np.cumsum(p)])
    idx = np.arange(len(p))
    lo = np.maximum(idx - half, 0)
    hi = np.minimum(idx + half + 1, len(p))
    return (c[hi] - c[lo]) / (hi - lo)


def lowpass(p: np.ndarray, dt: float, tau: float, y0: float | None = None) -> np.ndarray:
    """First-order low-pass filter (exact step response for piecewise-constant input).

    The filter starts in steady state at ``y0`` (default: the first sample).
    """
    if tau <= 0:
        return p.copy()
    k = 1.0 - math.exp(-dt / tau)
    y = np.empty_like(p)
    yy = p[0] if y0 is None else y0
    for i, x in enumerate(p):
        yy += (x - yy) * k
        y[i] = yy
    return y


@dataclass
class Pulse:
    start_s: float
    duration_s: float
    magnitude_kw: float
    kind: str  # "pulse", "sub-cycle", "load change"

    def to_dict(self) -> dict:
        return {k: (round(v, 4) if isinstance(v, float) else v) for k, v in asdict(self).items()}


def classify_pulses(steps: list[tuple[float, float, float]], frequency_hz: float,
                    limits: LimitSpec) -> list[Pulse]:
    """Find excursions above the preceding level and classify them per MIL-STD-1399-300B."""
    st = sorted(steps)
    out: list[Pulse] = []
    i = 0
    while i < len(st):
        if i == 0 or st[i][2] <= st[i - 1][2]:
            i += 1
            continue
        base = st[i - 1][2]
        t0 = st[i][0]
        j = i
        while j < len(st) and st[j][2] > base + 1e-9:
            j += 1
        t1 = st[j][0] if j < len(st) else st[-1][1]
        d = t1 - t0
        avg_in = sum((min(b, t1) - max(a, t0)) * v for a, b, v in st
                     if b > t0 and a < t1) / d
        pre0 = t0 - d
        avg_pre = sum((min(b, t0) - max(a, pre0)) * v for a, b, v in st
                      if b > pre0 and a < t0) / max(min(d, t0), 1e-12) if t0 > 0 else base
        cycle = limits.pulse_min_cycles / frequency_hz
        kind = "sub-cycle" if d <= cycle else ("pulse" if d < limits.pulse_max_s else "load change")
        out.append(Pulse(t0, d, avg_in - avg_pre, kind))
        i = j
    return out


@dataclass
class ComplianceResult:
    """Compliance of a source-side power trace with the MIL-STD-1399-300 limits."""

    peak_load_kw: float
    deviation_applies: bool
    max_deviation_kw: float
    t_max_deviation_s: float
    deviation_ok: bool
    max_ramp_kva_per_s: float
    ramp_limit_kva_per_s: float
    t_max_ramp_s: float
    ramp_ok: bool
    pulses: list[Pulse] = field(default_factory=list)
    repetitive: bool = False

    @property
    def passed(self) -> bool:
        return self.ramp_ok and (self.deviation_ok or not self.deviation_applies)

    def to_dict(self) -> dict:
        d = {k: (round(v, 3) if isinstance(v, float) else v) for k, v in asdict(self).items()
             if k != "pulses"}
        d["pulses"] = [p.to_dict() for p in self.pulses]
        d["passed"] = self.passed
        return d


def check_compliance(p_source: np.ndarray, dt: float, supply_kva: float, pf: float,
                     limits: LimitSpec, peak_load_kw: float,
                     pulses: list[Pulse] | None = None) -> ComplianceResult:
    """Check a source-side power trace against the deviation and ramp limits.

    ``peak_load_kw`` is the peak of the user equipment's own demand. It decides
    whether the deviation limit applies.
    """
    avg = centred_average(p_source, dt, limits.deviation_window_s)
    dev = np.abs(p_source - avg)
    # ignore the half-window at each end, where the centred average is truncated
    h = round(limits.deviation_window_s / 2 / dt)
    core = dev[h:len(dev) - h] if len(dev) > 2 * h else dev
    k = int(np.argmax(core))
    max_dev = float(core[k])
    w = max(1, round(limits.ramp_window_s / dt))
    s = p_source / pf
    if len(s) > w:
        ramps = np.abs(s[w:] - s[:-w]) / (w * dt)
        kr = int(np.argmax(ramps))
        max_ramp, t_ramp = float(ramps[kr]), kr * dt
    else:  # pragma: no cover
        max_ramp, t_ramp = 0.0, 0.0
    applies = limits.applies_min_kw < peak_load_kw < limits.applies_max_kw
    pulses = pulses or []
    starts = [p.start_s for p in pulses if p.kind == "pulse"]
    repetitive = any(b - a < limits.infrequent_period_s for a, b in itertools.pairwise(starts))
    lim_r = limits.ramp_pu_per_s * supply_kva
    return ComplianceResult(
        peak_load_kw=peak_load_kw, deviation_applies=applies, max_deviation_kw=max_dev,
        t_max_deviation_s=(k + h) * dt, deviation_ok=max_dev <= limits.deviation_kw + 1e-9,
        max_ramp_kva_per_s=max_ramp, ramp_limit_kva_per_s=lim_r, t_max_ramp_s=t_ramp,
        ramp_ok=max_ramp <= lim_r + 1e-9, pulses=pulses, repetitive=repetitive,
    )


@dataclass
class MagazineResponse:
    tau_s: float
    p_source: np.ndarray
    p_bus: np.ndarray  # storage power at the DC bus (+ = discharge)
    p_storage: np.ndarray  # storage power at its terminals, after efficiency
    energy_wh: np.ndarray  # cumulative energy drawn from storage

    @property
    def peak_discharge_kw(self) -> float:
        return float(self.p_storage.max())

    @property
    def peak_charge_kw(self) -> float:
        return float(-self.p_storage.min())

    @property
    def swing_wh(self) -> float:
        return float(self.energy_wh.max() - min(self.energy_wh.min(), 0.0))

    @property
    def non_restored_wh(self) -> float:
        return float(self.energy_wh[-1])


def magazine_response(p_load: np.ndarray, dt: float, tau: float,
                      efficiency: float) -> MagazineResponse:
    """Source and storage power for a low-pass smoothing controller with time constant tau."""
    ps = lowpass(p_load, dt, tau)
    pb = p_load - ps
    pst = np.where(pb > 0, pb / efficiency, pb * efficiency)
    e = np.cumsum(pst) * dt / 3.6  # kW s -> Wh
    return MagazineResponse(tau, ps, pb, pst, e)


@dataclass
class MagazineResult:
    load: str
    tau_s: float | None
    alpha_rad_s: float | None
    compliant: bool
    power_kw: float
    swing_wh: float
    non_restored_wh_per_cycle: float
    sc_installed_wh: float
    battery_installed_wh: float
    battery_power_limited: bool
    cycles_before_recharge: float | None
    with_magazine: ComplianceResult | None
    without_magazine: ComplianceResult
    sweep: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        d = {k: (round(v, 3) if isinstance(v, float) else v) for k, v in asdict(self).items()
             if k not in ("with_magazine", "without_magazine", "sweep")}
        d["with_magazine"] = self.with_magazine.to_dict() if self.with_magazine else None
        d["without_magazine"] = self.without_magazine.to_dict()
        d["sweep"] = self.sweep
        return d


def size_magazine(load: PulseLoad, supply_kva: float, frequency_hz: float,
                  limits: LimitSpec, mag: MagazineSpec) -> MagazineResult:
    """Smallest energy magazine that makes the source side of ``load`` compliant."""
    steps = load.step_list()
    _t, p = sample_steps(steps, mag.dt_s)
    pulses = classify_pulses(steps, frequency_hz, limits)
    peak = float(p.max())
    raw = check_compliance(p, mag.dt_s, supply_kva, load.pf, limits, peak, pulses)
    taus = np.geomspace(mag.tau_min_s, mag.tau_max_s, mag.tau_points)
    chosen: tuple[float, MagazineResponse, ComplianceResult] | None = None
    sweep = []
    for tau in taus:
        r = magazine_response(p, mag.dt_s, float(tau), mag.efficiency)
        c = check_compliance(r.p_source, mag.dt_s, supply_kva, load.pf, limits, peak, pulses)
        sweep.append({"tau_s": round(float(tau), 4), "max_deviation_kw": round(c.max_deviation_kw, 2),
                      "max_ramp_kva_per_s": round(c.max_ramp_kva_per_s, 1),
                      "storage_kw": round(r.peak_discharge_kw, 1),
                      "swing_wh": round(r.swing_wh, 2), "compliant": c.passed})
        if chosen is None and c.passed:
            chosen = (float(tau), r, c)
    if chosen is None:
        return MagazineResult(load.id, None, None, False, math.nan, math.nan, math.nan, math.nan,
                              math.nan, False, None, None, raw, sweep)
    tau, r, c = chosen
    m = 1.0 + mag.margin
    power = max(r.peak_discharge_kw, r.peak_charge_kw) * m
    swing = r.swing_wh
    sc = swing / mag.sc_usable_fraction * m
    batt_e = swing / mag.battery_usable_fraction * m
    batt_p = power / mag.battery_c_rate_max * 1000.0  # kW / (1/h) -> Wh
    nre = r.non_restored_wh
    usable = swing * m
    cycles = (usable / nre) if nre > 1e-9 else None
    return MagazineResult(
        load=load.id, tau_s=tau, alpha_rad_s=1.0 / tau, compliant=True, power_kw=power,
        swing_wh=swing, non_restored_wh_per_cycle=nre, sc_installed_wh=sc,
        battery_installed_wh=max(batt_e, batt_p), battery_power_limited=batt_p > batt_e,
        cycles_before_recharge=cycles, with_magazine=c, without_magazine=raw, sweep=sweep,
    )
