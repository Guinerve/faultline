"""DC protection checks: selectivity, sensitivity, converter blocking, pulse false trips.

For every mode, case (``max``: bolted fault, ``min``: high-resistance fault)
and fault-study bus the zone is simulated with the fault applied. Each
device's trip-time interval comes from the intact trace:

* SSCB overcurrent element: ``t_min`` is the first time the current has been
  above ``i_trip * (1 - tol)`` for ``t_detect * (1 - tol)``; ``t_max`` uses the
  high tolerances and adds ``t_interrupt``.
* SSCB di/dt element: the rise of the current magnitude over ``didt_window``
  divided by the window, against ``didt_trip`` with its tolerance.
* DC fuse: ``t_min`` when the integral of i^2 reaches the lower melting I2t,
  ``t_max`` when it reaches the upper clearing I2t. Past the end of the trace
  the last current is held.

Rules:

``dc_selectivity``
    On each converter's path to the fault, the downstream device must clear
    before the upstream device can trip: ``down.t_max + margin <= up.t_min``.
    Pairs whose order changes nothing (same loads kept) are skipped. A pair
    is labelled ``downstream`` when the fault is on an outgoing circuit and
    ``upstream`` when the path crosses a bus-tie (busbar division), after the
    DNV wording "short circuit protection with both downstream and upstream
    selectivity" (DNV Pt.4 Ch.8, read from an unofficial mirror; see
    docs/naval.md).
``dc_sensitivity``
    Each path that carries current must be interrupted within
    ``max_clearing_ms`` by a device, or by the converter blocking.
``converter_block``
    A converter that blocks on under-voltage before the fault is isolated
    from it takes its supply away from the healthy part of the zone.
``pulse_false_trip``
    A legitimate pulse (the loads' ``steps`` profiles) must not be able to
    trip any device, with ``pulse_margin`` on the thresholds. The fast window
    after the largest rising edge gives di/dt and peak current; the
    quasi-static envelope gives the sustained current over the whole profile.
``discrimination``
    A device that must clear a fault should see a fault signature outside the
    envelope of legitimate pulses: either a sustained current (the mean over
    the last 10 % of the fault window, after the capacitor discharge) above
    the pulse peak current, or a peak di/dt above the pulse peak di/dt, each
    with ``pulse_margin``. If neither, "a fault looks like a pulse" at that
    device: no current or di/dt threshold can separate them.

The coupling study (:func:`coupling_study`) repeats the pulse and a main-bus
fault for each smoothing time constant in ``study.smoothing_sweep_s`` and
reports what the upstream devices of the smoothing front end see.
"""

from __future__ import annotations

import itertools
import math
from dataclasses import asdict, dataclass, field

import numpy as np

from ..devices import Interval
from .model import SSCB, DCFuse, DCSystem
from .sim import QuasiStatic, Trace, quasi_static, simulate

__all__ = ["DCFinding", "DCReport", "check_dc", "coupling_study", "device_interval"]

INF = math.inf


def _first_sustained(mask: np.ndarray, n_hold: int) -> int | None:
    """Index at which ``mask`` has been true for ``n_hold`` consecutive samples."""
    if n_hold <= 1:
        w = np.flatnonzero(mask)
        return int(w[0]) if len(w) else None
    run = 0
    for k, m in enumerate(mask):
        run = run + 1 if m else 0
        if run >= n_hold:
            return k
    return None


def _rate(i_abs: np.ndarray, dt: float, window_s: float) -> np.ndarray:
    w = max(1, round(window_s / dt))
    r = np.zeros_like(i_abs)
    r[w:] = (i_abs[w:] - i_abs[:-w]) / (w * dt)
    return r


def _seen(dev: SSCB | DCFuse, i: np.ndarray) -> np.ndarray:
    """Current magnitude in the device's sensing direction."""
    if isinstance(dev, SSCB) and dev.directional == "forward":
        return np.maximum(i, 0.0)
    if isinstance(dev, SSCB) and dev.directional == "reverse":
        return np.maximum(-i, 0.0)
    return np.abs(i)


def device_interval(dev: SSCB | DCFuse, i: np.ndarray, dt: float) -> Interval:
    """Trip-time interval (s, from the start of the trace) of a DC device.

    ``i`` is the current from the device's bus into its branch. A directional
    SSCB only counts current in its set direction. A fuse's I2t is held past
    the end of the trace only if the last current is above 1.25 x rating
    (below that a fuse does not melt in this model).
    """
    a = _seen(dev, i)
    if isinstance(dev, DCFuse):
        e = np.cumsum(a * a) * dt
        lo, hi = dev.i2t_melt_a2s * (1 - dev.tol), dev.i2t_clear_a2s * (1 + dev.tol)

        def reach(level: float) -> float:
            k = np.searchsorted(e, level)
            if k < len(e):
                return k * dt
            last = a[-1]
            if last <= 1.25 * dev.rating_a:
                return INF
            return len(e) * dt + (level - e[-1]) / (last * last)

        return Interval(reach(lo), reach(hi))
    t_int = dev.t_interrupt_us * 1e-6
    out = []
    n_lo = max(1, round(dev.t_detect_us * (1 - dev.t_detect_tol) * 1e-6 / dt))
    n_hi = max(1, round(dev.t_detect_us * (1 + dev.t_detect_tol) * 1e-6 / dt))
    k_lo = _first_sustained(a >= dev.i_trip_a * (1 - dev.i_trip_tol), n_lo)
    k_hi = _first_sustained(a >= dev.i_trip_a * (1 + dev.i_trip_tol), n_hi)
    out.append(Interval(INF if k_lo is None else k_lo * dt,
                        INF if k_hi is None else k_hi * dt + t_int))
    if dev.didt_trip_a_per_us is not None:
        r = _rate(a, dt, dev.didt_window_us * 1e-6)
        d = dev.didt_trip_a_per_us * 1e6
        k_lo = _first_sustained(r >= d * (1 - dev.didt_tol), 1)
        k_hi = _first_sustained(r >= d * (1 + dev.didt_tol), 1)
        out.append(Interval(INF if k_lo is None else k_lo * dt,
                            INF if k_hi is None else k_hi * dt + t_int))
    return Interval(min(x.t_min for x in out), min(x.t_max for x in out))


@dataclass
class DCFinding:
    rule: str
    severity: str
    mode: str
    case: str
    location: str
    devices: list[dict]
    message: str
    detail: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class DCReport:
    system: str
    findings: list[DCFinding]
    faults_simulated: int
    pulse_events: int
    signatures: list[dict]
    coupling: list[dict] = field(default_factory=list)
    assumptions: list[str] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return not [f for f in self.findings if f.severity != "note"]

    def to_dict(self) -> dict:
        return {
            "system": self.system, "passed": self.passed,
            "faults_simulated": self.faults_simulated, "pulse_events": self.pulse_events,
            "findings": [f.to_dict() for f in self.findings],
            "signatures": self.signatures, "coupling": self.coupling,
            "assumptions": self.assumptions,
            "notes": [
                "Average-value model: no switching, no EMT, no arc or MOV detail.",
                "Devices do not open in the simulation; intervals come from the intact trace.",
                "Times are quantised to the simulation step.",
            ],
        }


def _us(t: float) -> str:
    if not math.isfinite(t):
        return "inf"
    return f"{t * 1e6:.0f} us" if t < 1e-3 else f"{t * 1e3:.2f} ms"


def _wit(dev: SSCB | DCFuse, iv: Interval, i: np.ndarray, dt: float, window_s: float) -> dict:
    a = _seen(dev, i)
    dev_id = dev.id
    return {"id": dev_id, "t_min_s": None if not math.isfinite(iv.t_min) else round(iv.t_min, 7),
            "t_max_s": None if not math.isfinite(iv.t_max) else round(iv.t_max, 7),
            "peak_a": round(float(a.max()), 1),
            "peak_didt_a_per_us": round(float(_rate(a, dt, window_s).max()) * 1e-6, 3)}


def _paths(sys: DCSystem, mode: str, trace: Trace, fault_bus: str, min_a: float):
    """(converter, devices ordered from the fault outward, bus-tie branches) per converter.

    A directional SSCB that sees less than ``min_a`` in its direction is
    dropped, as in the AC checker.
    """
    out = []
    for cid in sys.mode(mode).sources:
        if float(np.abs(trace.conv_i[cid]).max()) < min_a:
            continue
        steps = sys.path(mode, sys.converter(cid).bus, fault_bus)
        if steps is None:
            continue
        ordered: list[str] = []
        ties: list[str] = []
        for brid, u, _v in steps:
            br = sys.branch(brid)
            on = sys.devices_on(brid)
            near = "from" if br.from_bus == u else "to"
            ordered += [d.id for d in on if d.end == near] + [d.id for d in on if d.end != near]
            if br.bus_tie:
                ties.append(brid)
        ordered = [d for d in ordered
                   if not (isinstance(sys.device(d), SSCB) and sys.device(d).directional
                           and float(_seen(sys.device(d), trace.device_current(sys, d)).max())
                           < min_a)]
        out.append((cid, ordered[::-1], ties))
    return out


def _window_s(sys: DCSystem, dev_id: str) -> float:
    d = sys.device(dev_id)
    return d.didt_window_us * 1e-6 if isinstance(d, SSCB) else 20e-6


def check_dc(sys: DCSystem, *, modes: list[str] | None = None,
             coupling: bool = True) -> DCReport:
    """Run the DC fault, pulse and discrimination checks on every mode."""
    st = sys.study
    margin = st.selectivity_margin_us * 1e-6
    t_clear = st.max_clearing_ms * 1e-3
    findings: list[DCFinding] = []
    n_faults = n_pulses = 0
    sigs: dict[tuple[str, str], dict] = {}
    must_clear: dict[tuple[str, str], list[tuple[str, float, float]]] = {}

    for mode in modes or [m.id for m in sys.modes]:
        buses = [b for b in sys.energised(mode) if sys.bus(b).fault_study]
        for case, rf in (("max", st.r_fault_bolted_ohm), ("min", st.r_fault_high_ohm)):
            for fb in buses:
                tr = simulate(sys, mode, fault_bus=fb, r_fault=rf, t_fault=0.0)
                n_faults += 1
                dt = tr.dt
                ivs = {d.id: device_interval(d, tr.device_current(sys, d.id), dt)
                       for d in sys.devices if d.branch in tr.branch_i}
                paths = _paths(sys, mode, tr, fb, st.min_current_a)

                def kept(src_bus: str, dev_id: str, mode=mode) -> frozenset[str]:
                    r = sys.reach(mode, src_bus, removed=sys.device(dev_id).branch)
                    return frozenset(b for b in r if sys.bus(b).has_load)

                def wit(dev_id: str, tr=tr, ivs=ivs) -> dict:
                    return _wit(sys.device(dev_id), ivs[dev_id], tr.device_current(sys, dev_id),
                                tr.dt, _window_s(sys, dev_id))

                seen: set[tuple[str, str]] = set()
                for cid, devs, ties in paths:
                    src_bus = sys.converter(cid).bus
                    # selectivity
                    for k, (down, up) in enumerate(itertools.pairwise(devs)):
                        if (down, up) in seen or kept(src_bus, down) == kept(src_bus, up):
                            continue
                        seen.add((down, up))
                        d_iv, u_iv = ivs[down], ivs[up]
                        if not math.isfinite(u_iv.t_min):
                            continue
                        crosses_tie = sys.device(down).branch in ties or any(
                            sys.device(x).branch in ties for x in devs[: k + 1])
                        kind = "upstream" if crosses_tie else "downstream"
                        if d_iv.t_max + margin > u_iv.t_min:
                            findings.append(DCFinding(
                                "dc_selectivity", "non-selective", mode, case, fb,
                                [wit(down), wit(up)],
                                f"{kind} selectivity: {down} clears by {_us(d_iv.t_max)} but {up} "
                                f"can trip from {_us(u_iv.t_min)} (margin {_us(margin)})",
                                {"selectivity": kind, "source": cid}))
                    # sensitivity and converter blocking
                    t_block = tr.blocked_at.get(cid, INF)
                    best = min(devs, key=lambda d: ivs[d].t_max) if devs else None
                    t_best = ivs[best].t_max if best else INF
                    if best:  # the device that should clear this path (nearest if none trips)
                        must_clear.setdefault((mode, best), []).append(
                            (fb, *_sig(sys.device(best), tr.device_current(sys, best), dt,
                                       _window_s(sys, best),
                                       min(tr.blocked_at.values(), default=None))))
                    if min(t_best, t_block) > t_clear:
                        findings.append(DCFinding(
                            "dc_sensitivity", "uncleared", mode, case, fb,
                            [wit(d) for d in devs],
                            f"nothing interrupts the current from {cid} within "
                            f"{st.max_clearing_ms} ms (fastest sure device: "
                            f"{best or 'none'} at {_us(t_best)}; converter block: {_us(t_block)})",
                            {"source": cid}))
                    if math.isfinite(t_block):
                        cands = [d for d in devs if kept(src_bus, d)]
                        t_iso = min((ivs[d].t_max for d in cands), default=INF)
                        if cands and t_iso + margin > t_block:
                            d_iso = min(cands, key=lambda d: ivs[d].t_max)
                            findings.append(DCFinding(
                                "converter_block", "supply lost", mode, case, fb, [wit(d_iso)],
                                f"{cid} blocks on under-voltage at {_us(t_block)}, before "
                                f"{d_iso} isolates the fault ({_us(t_iso)}); the healthy part of "
                                "the zone loses this converter",
                                {"source": cid, "t_block_s": t_block}))

        # pulses
        for ld in sys.loads:
            t_rise = ld.first_rise_s()
            if t_rise is None:
                continue
            n_pulses += 1
            w0 = max(0.0, t_rise - 1e-3)
            tr = simulate(sys, mode, pulse=True, t_start=w0, t_end=st.pulse_window_ms * 1e-3)
            t_prof = max(b for _a, b, _v in ld.steps) + 1.0  # type: ignore[union-attr]
            qs = quasi_static(sys, mode, t_prof)
            for d in sys.devices:
                if d.branch not in tr.branch_i:
                    continue
                i_fast = tr.device_current(sys, d.id)
                i_slow = qs.device_current(sys, d.id)
                pk_i = max(float(_seen(d, i_fast).max()), float(_seen(d, i_slow).max()))
                pk_r = float(_rate(_seen(d, i_fast), tr.dt, _window_s(sys, d.id)).max())
                key = (mode, d.id)
                s = sigs.setdefault(key, {"mode": mode, "device": d.id, "pulse_peak_a": 0.0,
                                          "pulse_peak_didt_a_per_us": 0.0, "pulse_source": []})
                s["pulse_peak_a"] = max(s["pulse_peak_a"], round(pk_i, 1))
                s["pulse_peak_didt_a_per_us"] = max(s["pulse_peak_didt_a_per_us"],
                                                    round(pk_r * 1e-6, 4))
                s["pulse_source"].append(ld.id)
                f = _pulse_trip(d, i_fast, i_slow, tr.dt, st.pulse_margin)
                if f:
                    findings.append(DCFinding(
                        "pulse_false_trip", "false trip", mode, "pulse", ld.id,
                        [{"id": d.id, "peak_a": round(pk_i, 1),
                          "peak_didt_a_per_us": round(pk_r * 1e-6, 4)}],
                        f"pulse load {ld.id}: {f}", {"load": ld.id}))

    # discrimination: fault signature at the clearing device vs pulse envelope
    signatures = []
    for (mode, dev), faults in must_clear.items():
        s = sigs.get((mode, dev))
        if not s:
            continue
        f_pk = min(x[1] for x in faults)
        f_rate = min(x[2] for x in faults)
        row = dict(s, fault_min_sustained_a=round(f_pk, 1),
                   fault_min_peak_didt_a_per_us=round(f_rate * 1e-6, 4))
        lim = 1.0 + st.pulse_margin
        looks_like = f_pk <= s["pulse_peak_a"] * lim and f_rate * 1e-6 <= s[
            "pulse_peak_didt_a_per_us"] * lim
        row["fault_looks_like_pulse"] = looks_like
        signatures.append(row)
        if looks_like:
            findings.append(DCFinding(
                "discrimination", "fault looks like pulse", mode, "min", dev, [row],
                f"at {dev} the weakest fault it must clear gives a sustained {f_pk:.0f} A and a "
                f"peak {f_rate * 1e-6:.3f} A/us, inside the pulse envelope ({s['pulse_peak_a']:.0f} A, "
                f"{s['pulse_peak_didt_a_per_us']:.3f} A/us): no current or di/dt threshold "
                "separates them"))
    order = {"uncleared": 0, "supply lost": 1, "non-selective": 2, "false trip": 3,
             "fault looks like pulse": 4, "note": 5}
    findings.sort(key=lambda f: (order.get(f.severity, 9), f.mode, f.case, f.location))
    rep = DCReport(sys.name, findings, n_faults, n_pulses, signatures,
                   assumptions=list(sys.assumptions))
    if coupling:
        rep.coupling = coupling_study(sys)
    return rep


def _sig(dev: SSCB | DCFuse, i: np.ndarray, dt: float, window_s: float,
         t_cut: float | None = None) -> tuple[float, float]:
    """(sustained current, peak di/dt) of a fault trace as the device sees it.

    The sustained current is the mean over the last 10 % of the window that
    ends at ``t_cut`` (the first converter block, if any).
    """
    a = _seen(dev, i)
    k = len(a) if t_cut is None else max(1, min(len(a), int(t_cut / dt)))
    tail = a[int(0.9 * k):k] if k >= 10 else a[:k]
    return float(tail.mean()), float(_rate(a, dt, window_s).max())


def _pulse_trip(d: SSCB | DCFuse, i_fast: np.ndarray, i_slow: np.ndarray, dt: float,
                margin: float) -> str | None:
    """Reason a pulse could trip ``d`` (thresholds reduced by ``margin``), or None."""
    if isinstance(d, DCFuse):
        lim = d.rating_a * d.cyclic_factor / (1 + margin)
        pk = float(_seen(d, i_slow).max())
        if pk > lim:
            return (f"{d.id} carries {pk:.0f} A during the pulse duty, above its cyclic rating "
                    f"{d.rating_a * d.cyclic_factor:.0f} A less {margin:.0%} margin")
        iv = device_interval(d, i_fast, dt)
        if math.isfinite(iv.t_min):
            return f"{d.id} may melt during the pulse edge ({_us(iv.t_min)})"
        return None
    lo_i = d.i_trip_a * (1 - d.i_trip_tol) / (1 + margin)
    pk = max(float(_seen(d, i_fast).max()), float(_seen(d, i_slow).max()))
    if pk >= lo_i:
        return (f"{d.id} sees {pk:.0f} A, above its lowest overcurrent pickup "
                f"{d.i_trip_a * (1 - d.i_trip_tol):.0f} A less {margin:.0%} margin")
    if d.didt_trip_a_per_us is not None:
        r = float(_rate(_seen(d, i_fast), dt, d.didt_window_us * 1e-6).max())
        lo_r = d.didt_trip_a_per_us * 1e6 * (1 - d.didt_tol) / (1 + margin)
        if r >= lo_r:
            return (f"{d.id} sees {r * 1e-6:.3f} A/us, above its lowest di/dt pickup "
                    f"{d.didt_trip_a_per_us * (1 - d.didt_tol):.3f} A/us less {margin:.0%} margin: "
                    "a pulse looks like a fault")
    return None


def coupling_study(sys: DCSystem, mode: str | None = None) -> list[dict]:
    """Smoothing time constant against what protection sees, for pulses and faults.

    For each tau in ``study.smoothing_sweep_s`` (applied to every smoothing
    converter) the largest pulse load fires and, separately, a high-
    resistance fault is applied at ``study.coupling_fault_bus`` (default: the
    bus where the smoothing converter's branch lands). Reported per tau:

    * the storage peak power and the front end's peak power ramp (what the
      generator sees through the front end);
    * the front end's current di/dt during the pulse and its current rise in
      the fault window (what the AC feeder of the front end sees);
    * for every device on a converter's path to the fault bus, its pulse and
      fault signatures and whether one looks like the other.
    """
    st = sys.study
    mode = mode or sys.modes[0].id
    smooth = [c for c in sys.mode(mode).sources if sys.converter(c).role == "smoothing"]
    pulse_loads = [ld for ld in sys.loads if ld.first_rise_s() is not None]
    if not smooth or not pulse_loads:
        return []
    fault_bus = st.coupling_fault_bus
    if fault_bus is None:
        cbus = sys.converter(smooth[0]).bus
        br = next(b for b in sys.closed(mode) if cbus in (b.from_bus, b.to_bus))
        fault_bus = br.to_bus if br.from_bus == cbus else br.from_bus
    mon: list[str] = []
    for cid in sys.mode(mode).sources:
        steps = sys.path(mode, sys.converter(cid).bus, fault_bus) or []
        for brid, _u, _v in steps:
            mon += [d.id for d in sys.devices_on(brid) if d.id not in mon]
    ld = max(pulse_loads, key=lambda x: max(v for _a, _b, v in x.steps))  # type: ignore[union-attr]
    t_rise = ld.first_rise_s() or 0.0
    t_prof = max(b for _a, b, _v in ld.steps) + 1.0  # type: ignore[union-attr]
    fe = smooth[0]
    rows = []
    for tau in st.smoothing_sweep_s:
        sm = {c: tau for c in smooth}
        tp = simulate(sys, mode, pulse=True, t_start=max(0.0, t_rise - 1e-3),
                      t_end=st.pulse_window_ms * 1e-3, smoothing=sm)
        qs: QuasiStatic = quasi_static(sys, mode, t_prof, smoothing=sm)
        tf = simulate(sys, mode, fault_bus=fault_bus, r_fault=st.r_fault_high_ohm, smoothing=sm)
        fe_p = tp.conv_i[fe]
        fe_f = tf.conv_i[fe]
        row: dict = {
            "tau_s": tau, "fault_bus": fault_bus, "pulse_load": ld.id,
            "front_end": fe,
            "front_end_pulse_didt_a_per_ms": round(float(_rate(np.abs(fe_p), tp.dt, 1e-3).max())
                                                   * 1e-3, 3),
            "front_end_fault_rise_a": round(float(fe_f.max() - fe_f[0]), 1),
            "front_end_fault_didt_a_per_ms": round(float(_rate(fe_f, tf.dt, 1e-3).max()) * 1e-3, 3),
            "devices": [],
        }
        flags = []
        for dev in mon:
            d = sys.device(dev)
            w = _window_s(sys, dev)
            ip_f, ip_s = tp.device_current(sys, dev), qs.device_current(sys, dev)
            i_f = tf.device_current(sys, dev)
            p_pk = max(float(_seen(d, ip_f).max()), float(_seen(d, ip_s).max()))
            p_rate = float(_rate(_seen(d, ip_f), tp.dt, w).max())
            f_pk, f_rate = _sig(d, i_f, tf.dt, w, min(tf.blocked_at.values(), default=None))
            iv_f = device_interval(d, i_f, tf.dt)
            pulse_trip = _pulse_trip(d, ip_f, ip_s, tp.dt, st.pulse_margin)
            looks = (f_pk <= p_pk * (1 + st.pulse_margin) and f_rate <= p_rate * (1 + st.pulse_margin))
            entry = {
                "device": dev, "pulse_peak_a": round(p_pk, 1),
                "pulse_peak_didt_a_per_us": round(p_rate * 1e-6, 4),
                "fault_sustained_a": round(f_pk, 1),
                "fault_peak_didt_a_per_us": round(f_rate * 1e-6, 4),
                "fault_t_max_s": None if not math.isfinite(iv_f.t_max) else round(iv_f.t_max, 6),
                "pulse_looks_like_fault": pulse_trip is not None,
                "fault_looks_like_pulse": looks and f_pk > st.min_current_a,
            }
            row["devices"].append(entry)
            if entry["pulse_looks_like_fault"]:
                flags.append(f"{dev}: pulse looks like a fault")
            if entry["fault_looks_like_pulse"]:
                flags.append(f"{dev}: fault looks like a pulse")
        sk = qs.smooth_kw[fe]
        p_load = np.array([ld.power_at(float(t)) for t in qs.t])
        row["storage_peak_kw"] = round(float((p_load - sk).max()), 1)
        row["front_end_peak_ramp_kw_per_s"] = round(
            float(np.abs(np.diff(sk)).max() / st.quasi_static_dt_s) if len(sk) > 1 else 0.0, 1)
        if row["front_end_fault_rise_a"] <= max(1.0, 0.05 * sys.converter(fe).rated_a):
            flags.append(f"{fe} blind to {fault_bus} fault")
        row["flags"] = flags
        rows.append(row)
    return rows
