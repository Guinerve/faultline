"""Average-value time-domain simulation of a DC zone.

Two time scales:

* :func:`simulate` integrates the fast network (bus capacitors, cable R-L
  loops, converter current loops, constant-power loads) with a fixed step of
  a few microseconds for a few milliseconds. It is used for faults and for
  the first milliseconds of a pulse. Branch currents are implicit in their
  own resistance, node voltages are implicit in any fault conductance, and
  the coupling is symplectic (stable for ``dt < 2 sqrt(L C)``).
* :func:`quasi_static` steps a linear DC load flow on a coarse grid for the
  whole pulse profile. It gives the slow envelope (for example the current a
  smoothing front end draws over several seconds).

Converters are average-value current sources, not switching models. Bus
voltages are clamped at zero, as the freewheel diodes of a voltage-source
converter clamp a reversing DC link (the diode current itself is not
resolved). There is no EMT detail: no device commutation, no arc voltage, no SSCB snubber or MOV
energy. Devices do not open in the simulation: each device's trip-time
interval is read from the intact trace, as the AC checker does.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

from ..model import ModelError
from .model import DCSystem

__all__ = ["QuasiStatic", "Trace", "quasi_static", "simulate"]


@dataclass
class Trace:
    t: np.ndarray
    branch_i: dict[str, np.ndarray]  # from -> to, A
    bus_v: dict[str, np.ndarray]
    conv_i: dict[str, np.ndarray]
    blocked_at: dict[str, float] = field(default_factory=dict)
    dt: float = 0.0

    def device_current(self, sys: DCSystem, dev_id: str) -> np.ndarray:
        d = sys.device(dev_id)
        i = self.branch_i.get(d.branch)
        if i is None:
            return np.zeros_like(self.t)
        return i if d.end == "from" else -i


def _dc_solve(sys: DCSystem, mode: str, buses: list[str], p_loads: dict[str, float],
              smooth_kw: dict[str, float]) -> tuple[dict[str, float], dict[str, float], dict[str, float]]:
    """Linear DC load flow. Returns (bus voltages, branch currents from->to, converter currents)."""
    idx = {b: k for k, b in enumerate(buses)}
    n = len(buses)
    G = np.zeros((n, n))
    inj = np.zeros(n)
    brs = [b for b in sys.closed(mode) if b.from_bus in idx]
    for br in brs:
        i, j = idx[br.from_bus], idx[br.to_bus]
        g = 1.0 / br.r_ohm
        G[i, i] += g
        G[j, j] += g
        G[i, j] -= g
        G[j, i] -= g
    fixed: dict[str, float] = {}
    for _ in range(4):
        Gs, injs = G.copy(), inj.copy()
        for ld in sys.loads:
            if ld.bus in idx:
                injs[idx[ld.bus]] -= p_loads.get(ld.id, ld.p_kw) * 1000.0 / sys.bus(ld.bus).v_nom
        for cid in sys.mode(mode).sources:
            c = sys.converter(cid)
            k = idx[c.bus]
            vn = sys.bus(c.bus).v_nom
            if c.role == "smoothing":
                injs[k] += min(smooth_kw.get(cid, 0.0) * 1000.0 / vn, c.limit_a)
            elif cid in fixed:
                injs[k] += fixed[cid]
            else:
                Gs[k, k] += 1.0 / c.droop_ohm
                injs[k] += c.v_set_pu * vn / c.droop_ohm
        Gs[np.diag_indices(n)] += 1e-9
        v = np.linalg.solve(Gs, injs)
        changed = False
        for cid in sys.mode(mode).sources:
            c = sys.converter(cid)
            if c.role == "voltage" and cid not in fixed:
                ic = (c.v_set_pu * sys.bus(c.bus).v_nom - v[idx[c.bus]]) / c.droop_ohm
                lim_hi, lim_lo = c.limit_a, -c.reverse_limit_pu * c.rated_a
                if ic > lim_hi or ic < lim_lo:
                    fixed[cid] = min(max(ic, lim_lo), lim_hi)
                    changed = True
        if not changed:
            break
    vb = {b: float(v[idx[b]]) for b in buses}
    ib = {br.id: (vb[br.from_bus] - vb[br.to_bus]) / br.r_ohm for br in brs}
    ic: dict[str, float] = {}
    for cid in sys.mode(mode).sources:
        c = sys.converter(cid)
        vn = sys.bus(c.bus).v_nom
        if c.role == "smoothing":
            ic[cid] = min(smooth_kw.get(cid, 0.0) * 1000.0 / vn, c.limit_a)
        elif cid in fixed:
            ic[cid] = fixed[cid]
        else:
            ic[cid] = (c.v_set_pu * vn - vb[c.bus]) / c.droop_ohm
    return vb, ib, ic


def _measured_kw(sys: DCSystem, mode: str, conv_id: str, p_loads: dict[str, float]) -> float:
    """Power on a smoothing converter's measure branches: loads beyond each branch."""
    c = sys.converter(conv_id)
    total = 0.0
    for brid in c.measure:
        br = sys.branch(brid)
        # side of the branch away from the converter's bus
        near = br.from_bus if br.from_bus in sys.reach(mode, c.bus, removed=brid) else br.to_bus
        far = br.to_bus if near == br.from_bus else br.from_bus
        beyond = sys.reach(mode, far, removed=brid)
        total += sum(p_loads.get(ld.id, ld.p_kw) for ld in sys.loads if ld.bus in beyond)
    return total


@dataclass
class QuasiStatic:
    t: np.ndarray
    branch_i: dict[str, np.ndarray]
    conv_i: dict[str, np.ndarray]
    smooth_kw: dict[str, np.ndarray]

    def device_current(self, sys: DCSystem, dev_id: str) -> np.ndarray:
        d = sys.device(dev_id)
        i = self.branch_i.get(d.branch)
        if i is None:
            return np.zeros_like(self.t)
        return i if d.end == "from" else -i


def quasi_static(sys: DCSystem, mode: str, t_end: float, *,
                 smoothing: dict[str, float] | None = None) -> QuasiStatic:
    """Slow envelope over [0, t_end] with every load following its profile."""
    dt = sys.study.quasi_static_dt_s
    buses = sys.energised(mode)
    t = np.arange(0.0, t_end, dt)
    conv = [c for c in sys.mode(mode).sources]
    y = {}
    p0 = {ld.id: ld.power_at(0.0) for ld in sys.loads}
    for cid in conv:
        if sys.converter(cid).role == "smoothing":
            y[cid] = _measured_kw(sys, mode, cid, p0)
    bi = {br.id: np.zeros(len(t)) for br in sys.closed(mode) if br.from_bus in buses}
    ci = {cid: np.zeros(len(t)) for cid in conv}
    sk = {cid: np.zeros(len(t)) for cid in y}
    for k, tk in enumerate(t):
        p = {ld.id: ld.power_at(float(tk)) for ld in sys.loads}
        for cid, prev in list(y.items()):
            c = sys.converter(cid)
            tau = (smoothing or {}).get(cid, c.smoothing_tau_s)
            target = _measured_kw(sys, mode, cid, p)
            y[cid] = target if tau <= 0 else prev + (target - prev) * (1 - math.exp(-dt / tau))
            sk[cid][k] = y[cid]
        _, ib, ic = _dc_solve(sys, mode, buses, p, y)
        for b, v in ib.items():
            bi[b][k] = v
        for cid, v in ic.items():
            ci[cid][k] = v
    return QuasiStatic(t, bi, ci, sk)


def simulate(sys: DCSystem, mode: str, *, fault_bus: str | None = None,
             r_fault: float | None = None, t_fault: float = 0.0, t_start: float = 0.0,
             t_end: float | None = None, dt: float | None = None,
             smoothing: dict[str, float] | None = None, pulse: bool = False) -> Trace:
    """Fast average-value simulation from steady state at ``t_start``.

    With ``fault_bus`` a fault of ``r_fault`` ohm is applied at ``t_start +
    t_fault``. With ``pulse=True`` the loads follow their ``steps`` profiles
    (time measured from 0, so pass ``t_start`` just before a rising edge).
    Otherwise loads hold the power they had at ``t_start``.
    """
    st = sys.study
    dt = dt or st.dt_us * 1e-6
    t_end = t_end or st.t_end_ms * 1e-3
    if not sys.is_radial(mode):
        raise ModelError(f"DC mode {mode}: closed loop; the v0.3 DC layer needs radial modes")
    buses = sys.energised(mode)
    if fault_bus is not None and fault_bus not in buses:
        raise ModelError(f"DC bus {fault_bus} is not energised in mode {mode}")
    idx = {b: k for k, b in enumerate(buses)}
    n = len(buses)
    C = [sys.bus(b).c_mf * 1e-3 for b in buses]
    vnom = [sys.bus(b).v_nom for b in buses]
    brs = [b for b in sys.closed(mode) if b.from_bus in idx]
    bf = [idx[b.from_bus] for b in brs]
    bt = [idx[b.to_bus] for b in brs]
    R = [b.r_ohm for b in brs]
    L = [b.l_h for b in brs]
    bpos = {b.id: k for k, b in enumerate(brs)}
    for k in range(len(brs)):
        if dt >= 2 * math.sqrt(L[k] * min(C[bf[k]], C[bt[k]])):
            raise ModelError(f"DC step {dt * 1e6:.1f} us is too long for branch {brs[k].id}; "
                             "lower study.dt_us")

    # steady state at t_start
    p_start = {ld.id: ld.power_at(t_start) for ld in sys.loads}
    conv_ids = list(sys.mode(mode).sources)
    smooth0 = {cid: _measured_kw(sys, mode, cid, p_start) for cid in conv_ids
               if sys.converter(cid).role == "smoothing"}
    vb, ib0, ic0 = _dc_solve(sys, mode, buses, p_start, smooth0)
    v = [vb[b] for b in buses]
    ib = [ib0[b.id] for b in brs]
    convs = [sys.converter(c) for c in conv_ids]
    ic = [ic0[c] for c in conv_ids]
    ysm = [smooth0.get(c, 0.0) * 1000.0 for c in conv_ids]  # W
    uv_t = [0.0] * len(convs)
    blocked: dict[str, float] = {}
    kcc = [1.0 - math.exp(-dt / (c.tau_ms * 1e-3)) for c in convs]
    taus = [(smoothing or {}).get(c.id, c.smoothing_tau_s) for c in convs]
    ksm = [1.0 if tau <= 0 else 1.0 - math.exp(-dt / tau) for tau in taus]
    cbus = [idx[c.bus] for c in convs]
    meas = [[(bpos[m], 1.0 if sys.branch(m).from_bus == c.bus or
              sys.branch(m).from_bus in sys.reach(mode, c.bus, removed=m) else -1.0)
             for m in c.measure if m in bpos] for c in convs]
    loads = [ld for ld in sys.loads if ld.bus in idx]
    lbus = [idx[ld.bus] for ld in loads]
    pl = [p_start[ld.id] * 1000.0 for ld in loads]
    slew = [math.inf if ld.ramp_kw_per_ms is None else ld.ramp_kw_per_ms * 1e6 for ld in loads]
    fk = idx[fault_bus] if fault_bus is not None else -1
    gf = 1.0 / r_fault if (fault_bus is not None and r_fault) else 0.0

    nsteps = round(t_end / dt)
    T = np.arange(nsteps) * dt + t_start
    BI = np.zeros((len(brs), nsteps))
    BV = np.zeros((n, nsteps))
    CI = np.zeros((len(convs), nsteps))
    nb = len(brs)
    for s in range(nsteps):
        t_rel = s * dt
        tt = t_start + t_rel
        # converters
        for k, c in enumerate(convs):
            if c.id in blocked:
                ic[k] = 0.0
                continue
            vk = v[cbus[k]]
            if c.role == "voltage":
                cmd = (c.v_set_pu * vnom[cbus[k]] - vk) / c.droop_ohm
            else:
                pm = 0.0
                for bi_, sgn in meas[k]:
                    pm += v[bf[bi_]] * ib[bi_] * sgn
                ysm[k] += (pm - ysm[k]) * ksm[k]
                cmd = ysm[k] / vnom[cbus[k]]
            hi, lo = c.limit_a, -c.reverse_limit_pu * c.rated_a
            cmd = hi if cmd > hi else (max(cmd, lo))
            ic[k] += (cmd - ic[k]) * kcc[k]
            if c.uv_block_pu is not None:
                if vk < c.uv_block_pu * vnom[cbus[k]]:
                    uv_t[k] += dt
                    if uv_t[k] >= c.uv_block_ms * 1e-3:
                        blocked[c.id] = tt
                        ic[k] = 0.0
                else:
                    uv_t[k] = 0.0
        # loads (constant power, constant current below 0.5 pu)
        il = []
        for k, ld in enumerate(loads):
            target = (ld.power_at(tt) if pulse else p_start[ld.id]) * 1000.0
            step = slew[k] * dt
            d = target - pl[k]
            pl[k] += d if abs(d) <= step else math.copysign(step, d)
            il.append(pl[k] / max(v[lbus[k]], 0.5 * vnom[lbus[k]]))
        # branches
        for k in range(nb):
            ib[k] = (ib[k] + dt / L[k] * (v[bf[k]] - v[bt[k]])) / (1.0 + dt * R[k] / L[k])
        # nodes
        inj = [0.0] * n
        for k in range(len(convs)):
            inj[cbus[k]] += ic[k]
        for k in range(len(loads)):
            inj[lbus[k]] -= il[k]
        for k in range(nb):
            inj[bf[k]] -= ib[k]
            inj[bt[k]] += ib[k]
        g_on = gf if (fk >= 0 and t_rel >= t_fault) else 0.0
        for k in range(n):
            g = g_on if k == fk else 0.0
            vk = (C[k] * v[k] + dt * inj[k]) / (C[k] + dt * g)
            v[k] = max(0.0, vk)  # converter freewheel diodes clamp reversal
        for k in range(nb):
            BI[k, s] = ib[k]
        for k in range(n):
            BV[k, s] = v[k]
        for k in range(len(convs)):
            CI[k, s] = ic[k]
    return Trace(
        t=T, branch_i={b.id: BI[k] for k, b in enumerate(brs)},
        bus_v={b: BV[k] for b, k in idx.items()},
        conv_i={c.id: CI[k] for k, c in enumerate(convs)}, blocked_at=blocked, dt=dt,
    )
