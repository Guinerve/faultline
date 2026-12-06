"""Phasor-domain sequence-network fault solver.

The solver builds positive-, negative- and zero-sequence bus admittance
matrices for one operating mode and one case, then solves an augmented linear
system that includes the fault boundary equations for a three-phase (``3ph``),
line-to-line (``LL``, phases b-c) or line-to-ground (``LG``, phase a) fault at
one bus.

Cases:

* ``max``: voltage factor ``c_max`` (IEC 60909 style), cables at 20 degC,
  the grid at ``sk_mva``. Use it for ratings and for selectivity at high current.
* ``min``: voltage factor ``c_min``, cable resistance multiplied by
  ``cable_r_factor_min``, the grid at ``sk_min_mva``. Use it for sensitivity.

Grid equivalents and gensets are voltage sources ``E = c`` behind their
impedance. Inverters are voltage-dependent current sources with a phase
current limit, solved by a fixed-point iteration that switches each inverter
between its linear state and its current-limited state. If the iteration does
not converge the solver raises :class:`ConvergenceError`. It never returns an
unconverged answer.

Pre-fault load current is neglected, as in the IEC 60909 equivalent-source
method. Transformer phase shifts are applied when reporting currents, which is
exact for radial networks. The IEC 60909 impedance correction factors
(K_T, K_G) are not applied.
"""

from __future__ import annotations

import cmath
import math
from collections import deque
from dataclasses import dataclass, field
from enum import Enum

import numpy as np

from .model import Genset, GridSource, InverterSource, ModelError, Network, Switch, Transformer

__all__ = [
    "Case",
    "ConvergenceError",
    "FaultResult",
    "FaultSolver",
    "FaultType",
    "SourceCurrent",
    "TerminalCurrent",
    "fault_sweep",
    "solve_fault",
]

A_OP = cmath.exp(2j * math.pi / 3)
_A = np.array([[1, 1, 1], [1, A_OP**2, A_OP], [1, A_OP, A_OP**2]], dtype=complex)
_EPS = 1e-9  # tiny shunt admittance (pu) so floating sequence networks stay solvable
_SWITCH_Z = 1e-6j


class Case(str, Enum):
    MAX = "max"
    MIN = "min"


class FaultType(str, Enum):
    THREE_PHASE = "3ph"
    LINE_LINE = "LL"
    LINE_GROUND = "LG"


class ConvergenceError(RuntimeError):
    """The inverter fixed-point iteration did not converge."""


@dataclass(frozen=True)
class TerminalCurrent:
    """Sequence currents in amps at one terminal, in the fault-bus reference frame.

    The direction is from the bus into the element (for branches) or from the
    source into the bus (for sources).
    """

    i0: complex
    i1: complex
    i2: complex

    @property
    def phases(self) -> tuple[float, float, float]:
        ia, ib, ic = _A @ np.array([self.i0, self.i1, self.i2])
        return (float(abs(ia)), float(abs(ib)), float(abs(ic)))

    @property
    def phasors(self) -> tuple[complex, complex, complex]:
        """Phase current phasors (a, b, c) in amps."""
        ia, ib, ic = _A @ np.array([self.i0, self.i1, self.i2])
        return (complex(ia), complex(ib), complex(ic))

    @property
    def max_phase_a(self) -> float:
        return max(self.phases)

    @property
    def residual_a(self) -> float:
        return abs(3 * self.i0)

    def to_dict(self) -> dict:
        ia, ib, ic = self.phases
        return {
            "ia_a": round(ia, 3), "ib_a": round(ib, 3), "ic_a": round(ic, 3),
            "max_phase_a": round(self.max_phase_a, 3), "residual_a": round(self.residual_a, 3),
            "i1_a": round(abs(self.i1), 3), "i2_a": round(abs(self.i2), 3),
            "i0_a": round(abs(self.i0), 3),
        }


@dataclass(frozen=True)
class SourceCurrent:
    id: str
    kind: str
    current: TerminalCurrent
    control: str | None = None
    rated_a: float | None = None
    limit_a: float | None = None
    demand_a: float | None = None
    saturated: bool = False

    def to_dict(self) -> dict:
        d = {"id": self.id, "kind": self.kind, **self.current.to_dict()}
        if self.kind == "inverter":
            d.update(control=self.control, rated_a=_r(self.rated_a), limit_a=_r(self.limit_a),
                     demand_a=_r(self.demand_a), saturated=self.saturated)
        return d


def _r(x: float | None) -> float | None:
    return None if x is None else round(x, 3)


@dataclass
class FaultResult:
    """Result of one fault: currents at the fault, in every branch, device and source."""

    mode: str
    case: str
    bus: str
    fault_type: str
    fault_current_a: float
    fault: TerminalCurrent
    voltages_pu: dict[str, tuple[float, float, float]]
    branch_currents: dict[str, tuple[TerminalCurrent, TerminalCurrent]]
    device_currents: dict[str, TerminalCurrent]
    source_currents: dict[str, SourceCurrent]
    iterations: int
    voltage_phasors_pu: dict[str, tuple[complex, complex, complex]] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "mode": self.mode, "case": self.case, "bus": self.bus,
            "fault_type": self.fault_type,
            "fault_current_a": round(self.fault_current_a, 3),
            "iterations": self.iterations,
            "devices": {k: v.to_dict() for k, v in self.device_currents.items()},
            "sources": {k: v.to_dict() for k, v in self.source_currents.items()},
            "voltages_pu": {k: [round(x, 5) for x in v] for k, v in self.voltages_pu.items()},
        }


@dataclass
class _Inv:
    src: InverterSource
    i: int
    control: str
    rated_pu: float
    rated_a: float
    lim_pu: float
    yv: complex
    rot2: complex  # e^{j angle} of the negative-sequence policy
    s: float = 1.0  # current-limit scale factor in (0, 1]
    k2: float = 0.0  # negative-sequence gain, pu current (rating) per pu voltage
    i1: complex = 0j  # grid-following positive-sequence demand estimate (system pu)
    hist: tuple[float, float] | None = None  # (log s, h) for the secant step
    frame: complex = 1 + 0j  # rotation from the fault-bus frame to the inverter's own frame
    pm: float = 0.0
    a1: complex = 0j
    a2: complex = 0j

    @property
    def sat(self) -> bool:
        return self.s < 1.0 - 1e-9

    def y2(self) -> complex:
        """Negative-sequence admittance (load convention) before scaling."""
        return -self.k2 * self.rated_pu * self.rot2


def _phase_max(i1: complex, i2: complex) -> float:
    return max(abs(i1 + i2), abs(A_OP**2 * i1 + A_OP * i2), abs(A_OP * i1 + A_OP**2 * i2))


def _rx(z: float, x_r: float) -> complex:
    r = z / math.sqrt(1 + x_r * x_r)
    return complex(r, r * x_r)


class FaultSolver:
    """Fault solver for one network, mode and case. Build once, solve many faults."""

    def __init__(self, network: Network, mode: str, case: Case | str = Case.MAX, *,
                 max_iter: int = 400, tol: float = 1e-8) -> None:
        self.net = network
        self.mode = mode
        self.case = Case(case)
        self.max_iter = max_iter
        self.tol = tol
        network.check_mode(mode)
        st = network.study
        self.c = st.c_max if self.case is Case.MAX else st.c_min
        self.rf = 1.0 if self.case is Case.MAX else st.cable_r_factor_min
        self.zf_ohm = (st.fault_resistance_ohm_max if self.case is Case.MAX
                       else st.fault_resistance_ohm_min)
        sb = st.s_base_mva
        self.buses = network.energised_buses(mode)
        self.idx = {b: k for k, b in enumerate(self.buses)}
        n = self.n = len(self.buses)
        self.kv = {b: network.bus(b).kv for b in self.buses}
        self.zbase = {b: self.kv[b] ** 2 / sb for b in self.buses}
        self.ibase = {b: sb * 1000.0 / (math.sqrt(3) * self.kv[b]) for b in self.buses}

        Y1 = np.zeros((n, n), complex)
        Y2 = np.zeros((n, n), complex)
        Y0 = np.zeros((n, n), complex)
        self.J1 = np.zeros(n, complex)
        self.elements: list[tuple[str, int, int, complex, complex, complex | None,
                                  complex, complex]] = []
        energised = set(self.buses)
        for br in network.closed_branches(mode):
            if br.from_bus not in energised:
                continue
            i, j = self.idx[br.from_bus], self.idx[br.to_bus]
            y0s, y0f, y0t = None, 0j, 0j
            if isinstance(br, Switch):
                y1 = y2 = 1 / _SWITCH_Z
                y0s = 1 / _SWITCH_Z
            elif isinstance(br, Transformer):
                z = br.uk_pct / 100.0 * sb / (br.sn_kva / 1000.0)
                z1 = _rx(z, br.x_r)
                y1 = y2 = 1 / z1
                y0 = 1 / (br.z0_z1 * z1)
                hv_g = br.hv_winding in ("YN", "ZN")
                lv_g = br.lv_winding in ("yn", "zn")
                if hv_g and lv_g:
                    y0s = y0
                elif hv_g and br.lv_winding == "d":
                    y0f = y0
                elif br.hv_winding == "D" and lv_g:
                    y0t = y0
            else:  # cable
                zb = self.zbase[br.from_bus]
                k = br.length_m / 1000.0 / br.parallel / zb
                z1 = complex(br.r1_ohm_per_km * self.rf, br.x1_ohm_per_km) * k
                z0 = complex(br.r0_ohm_per_km * self.rf, br.x0_ohm_per_km) * k
                y1 = y2 = 1 / z1
                y0s = 1 / z0
            for Y, y in ((Y1, y1), (Y2, y2)):
                Y[i, i] += y
                Y[j, j] += y
                Y[i, j] -= y
                Y[j, i] -= y
            if y0s is not None:
                Y0[i, i] += y0s
                Y0[j, j] += y0s
                Y0[i, j] -= y0s
                Y0[j, i] -= y0s
            Y0[i, i] += y0f
            Y0[j, j] += y0t
            self.elements.append((br.id, i, j, y1, y2, y0s, y0f, y0t))

        self.vsources: list[tuple[str, str, int, complex, complex, complex]] = []
        self.invs: list[_Inv] = []
        for sid in network.mode(mode).sources:
            s = network.source(sid)
            if s.bus not in energised:
                continue
            i = self.idx[s.bus]
            if isinstance(s, GridSource):
                sk = s.sk_mva if self.case is Case.MAX else (s.sk_min_mva or s.sk_mva)
                z1 = _rx(self.c * sb / sk, s.x_r)
                y1 = y2 = 1 / z1
                y0 = 0j if s.z0_z1 is None else 1 / (s.z0_z1 * z1)
                self.vsources.append((s.id, s.kind, i, y1, y2, y0))
            elif isinstance(s, Genset):
                scale = sb / (s.sn_kva / 1000.0)
                ra = s.xd_pp / s.x_r
                z1 = complex(ra, s.xd_pp) * scale
                z2 = complex(ra, s.x2_pu or s.xd_pp) * scale
                y0 = 0j
                if s.neutral_grounded:
                    y0 = 1 / (complex(ra, s.x0_pu or s.xd_pp / 2) * scale)
                self.vsources.append((s.id, s.kind, i, 1 / z1, 1 / z2, y0))
            elif isinstance(s, InverterSource):
                rated_a = s.rated_current_a(self.kv[s.bus])
                rated_pu = rated_a / self.ibase[s.bus]
                zv = complex(*s.virtual_impedance_pu) / rated_pu
                if abs(zv) == 0:
                    raise ModelError(f"inverter {s.id}: virtual impedance must be non-zero")
                ns = s.negative_sequence
                self.invs.append(_Inv(
                    src=s, i=i, control=s.control_in(mode), rated_pu=rated_pu, rated_a=rated_a,
                    lim_pu=s.limit_pu(mode) * rated_pu, yv=1 / zv,
                    rot2=cmath.exp(1j * math.radians(ns.angle_deg)),
                ))
        for g in network.grounding:
            if g.bus in energised:
                i = self.idx[g.bus]
                z0 = complex(g.r0_ohm, g.x0_ohm) / self.zbase[g.bus]
                if abs(z0) == 0:
                    raise ModelError(f"grounding {g.id}: impedance must be non-zero")
                Y0[i, i] += 1 / z0
        for vs in self.vsources:
            _, _, i, y1, y2, y0 = vs
            Y1[i, i] += y1
            Y2[i, i] += y2
            Y0[i, i] += y0
            self.J1[i] += y1 * self.c
        for Y in (Y1, Y2, Y0):
            Y[np.diag_indices(n)] += _EPS
        self.Y1, self.Y2, self.Y0 = Y1, Y2, Y0
        self.theta = self._phase_angles()

    # ---------------------------------------------------------------- helpers
    def _phase_angles(self) -> dict[str, float]:
        """Positive-sequence phase angle (rad) of each bus from transformer clock numbers."""
        theta: dict[str, float] = {}
        adj = self.net.adjacency(self.mode)
        for root in self.buses:
            if root in theta:
                continue
            theta[root] = 0.0
            q = deque([root])
            while q:
                u = q.popleft()
                for v, brid in adj[u]:
                    if v in theta:
                        continue
                    br = self.net.branch(brid)
                    shift = 0.0
                    if isinstance(br, Transformer):
                        shift = math.radians(30.0 * br.clock)
                        shift = -shift if br.from_bus == u else shift
                    theta[v] = theta[u] + shift
                    q.append(v)
        return theta

    def _gfl_demand(self, inv: _Inv, v1: complex) -> complex:
        """Grid-following current demand. The PLL holds the pre-fault angle (0 rad)."""
        s = inv.src
        lim = inv.lim_pu / inv.rated_pu
        iq = min(s.k_factor * max(0.0, 1.0 - abs(v1)), lim)
        ip = min(s.p_pre_pu, math.sqrt(max(0.0, lim * lim - iq * iq)))
        return complex(ip, -iq) * inv.rated_pu

    def _neg_on(self, inv: _Inv) -> bool:
        return inv.src.negative_sequence.policy != "suppressed"

    def _assemble(self, base: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        n = self.n
        M = base.copy()
        rhs = np.zeros(base.shape[0], complex)
        Y1e, Y2e, J1e = self.Y1.copy(), self.Y2.copy(), self.J1.copy()
        for inv in self.invs:
            if inv.control == "grid_forming":
                Y1e[inv.i, inv.i] += inv.s * inv.yv
                J1e[inv.i] += inv.s * inv.yv * self.c
            else:
                J1e[inv.i] += inv.s * inv.i1
            if self._neg_on(inv):
                Y2e[inv.i, inv.i] += inv.s * inv.y2()
        M[:n, :n] = Y1e
        M[n:2 * n, n:2 * n] = Y2e
        rhs[:n] = J1e
        return M, rhs

    # ------------------------------------------------------------------ solve
    def solve(self, bus: str, fault_type: FaultType | str) -> FaultResult:
        """Solve one fault and return currents at the fault, branches, devices and sources.

        Each inverter is a Norton equivalent scaled by a limit factor ``s`` in
        (0, 1]. A grid-forming unit is ``s * yv`` in parallel with ``s * yv * E``.
        A grid-following unit injects ``s * I(|V1|)``. The negative-sequence
        policy is an admittance ``s * y2`` (``ieee2800``: fixed gain; ``aemo``:
        gain adjusted until ``|I2| = ratio * |I1|``). The iteration finds the
        ``s`` at which the largest phase current equals the limit, which is the
        same operating point as current-reference saturation.
        """
        ft = FaultType(fault_type)
        if bus not in self.idx:
            raise ModelError(f"bus {bus!r} is not energised in mode {self.mode!r}")
        n, f = self.n, self.idx[bus]
        zf = self.zf_ohm / self.zbase[bus]
        N = 3 * n + 3
        base = np.zeros((N, N), complex)
        base[2 * n:3 * n, 2 * n:3 * n] = self.Y0
        base[f, 3 * n] = 1
        base[n + f, 3 * n + 1] = 1
        base[2 * n + f, 3 * n + 2] = 1
        r = 3 * n
        if ft is FaultType.THREE_PHASE:
            base[r, f], base[r, 3 * n] = 1, -zf
            base[r + 1, 3 * n + 1] = 1
            base[r + 2, 3 * n + 2] = 1
        elif ft is FaultType.LINE_LINE:
            base[r, 3 * n + 2] = 1
            base[r + 1, 3 * n], base[r + 1, 3 * n + 1] = 1, 1
            base[r + 2, f], base[r + 2, n + f], base[r + 2, 3 * n] = 1, -1, -zf
        else:
            base[r, 3 * n], base[r, 3 * n + 1] = 1, -1
            base[r + 1, 3 * n], base[r + 1, 3 * n + 2] = 1, -1
            base[r + 2, f], base[r + 2, n + f], base[r + 2, 2 * n + f] = 1, 1, 1
            base[r + 2, 3 * n] = -3 * zf

        th0 = self.theta[bus]
        for inv in self.invs:
            ns = inv.src.negative_sequence
            inv.s, inv.hist = 1.0, None
            inv.frame = cmath.exp(1j * (self.theta[self.buses[inv.i]] - th0))
            inv.k2 = ns.gain if ns.policy == "ieee2800" else (2.0 if ns.policy == "aemo" else 0.0)
            inv.i1 = self._gfl_demand(inv, complex(self.c)) if inv.control != "grid_forming" else 0j
        alpha = 0.5
        x = None
        for it in range(1, self.max_iter + 1):
            M, rhs = self._assemble(base)
            try:
                x = np.linalg.solve(M, rhs)
            except np.linalg.LinAlgError as exc:  # pragma: no cover
                raise ConvergenceError(f"singular system for {ft.value} fault at {bus}") from exc
            if not self.invs:
                break
            V1, V2 = x[:n], x[n:2 * n]
            res = 0.0
            for inv in self.invs:
                ns = inv.src.negative_sequence
                v1, v2 = V1[inv.i], V2[inv.i]
                if inv.control == "grid_forming":
                    d1 = inv.yv * (self.c - v1)
                else:
                    d1 = self._gfl_demand(inv, v1)
                    res = max(res, abs(d1 - inv.i1) / inv.rated_pu)
                    inv.i1 = inv.i1 + alpha * (d1 - inv.i1)
                    d1 = inv.i1
                d2 = -inv.y2() * v2 if self._neg_on(inv) else 0j
                inv.pm = _phase_max(d1 * inv.frame, d2 / inv.frame)
                inv.a1, inv.a2 = inv.s * d1, inv.s * d2
                if ns.policy == "aemo" and abs(v2) > 1e-9:
                    k_t = min(ns.ratio * abs(d1) / (inv.rated_pu * abs(v2)), 1e3)
                    res = max(res, abs(k_t - inv.k2) / max(1.0, inv.k2))
                    inv.k2 = inv.k2 + alpha * (k_t - inv.k2)
                # limit factor: find s with s * pm == limit, or s = 1 if pm <= limit
                if inv.pm <= inv.lim_pu and inv.s >= 1.0:
                    inv.hist = None
                    continue
                if inv.pm <= 0:
                    continue
                h = math.log(inv.s * inv.pm / inv.lim_pu)
                ls = math.log(inv.s)
                res = max(res, abs(h))
                step = None
                if inv.hist is not None:
                    ls0, h0 = inv.hist
                    if abs(h - h0) > 1e-14 and (h - h0) * (ls - ls0) > 0:
                        step = -h * (ls - ls0) / (h - h0)
                if step is None:
                    step = math.log(inv.lim_pu / inv.pm) - ls  # fixed-point step: s = lim / pm
                step = max(-5.0, min(5.0, step))
                inv.hist = (ls, h)
                inv.s = min(1.0, math.exp(ls + step))
            if res < self.tol:
                break
        else:
            raise ConvergenceError(
                f"inverter fixed point did not converge for {ft.value} fault at {bus} "
                f"(mode {self.mode}, case {self.case.value}) after {self.max_iter} iterations"
            )
        assert x is not None
        prospective = self._prospective(base) if any(i.sat for i in self.invs) else {}
        return self._result(bus, ft, x, prospective, it)

    def _prospective(self, base: np.ndarray) -> dict[int, float]:
        """Phase current each inverter would carry without its limit (all s = 1)."""
        saved = [(inv.s, inv.i1) for inv in self.invs]
        for inv in self.invs:
            inv.s = 1.0
        M, rhs = self._assemble(base)
        x = np.linalg.solve(M, rhs)
        n = self.n
        out = {}
        for inv in self.invs:
            v1, v2 = x[inv.i], x[n + inv.i]
            d1 = inv.yv * (self.c - v1) if inv.control == "grid_forming" else inv.i1
            d2 = -inv.y2() * v2 if self._neg_on(inv) else 0j
            out[id(inv)] = _phase_max(d1 * inv.frame, d2 / inv.frame)
        for inv, (s, i1) in zip(self.invs, saved):
            inv.s, inv.i1 = s, i1
        return out

    # ----------------------------------------------------------------- output
    def _result(self, bus: str, ft: FaultType, x: np.ndarray,
                prospective: dict[int, float], iterations: int) -> FaultResult:
        n = self.n
        V1, V2, V0 = x[:n], x[n:2 * n], x[2 * n:3 * n]
        th0 = self.theta[bus]

        def tc(b: str, i0: complex, i1: complex, i2: complex) -> TerminalCurrent:
            k = self.ibase[b]
            rot = cmath.exp(1j * (self.theta[b] - th0))
            return TerminalCurrent(i0 * k, i1 * k * rot, i2 * k / rot)

        f_seq = tc(bus, x[3 * n + 2], x[3 * n], x[3 * n + 1])
        branches: dict[str, tuple[TerminalCurrent, TerminalCurrent]] = {}
        for brid, i, j, y1, y2, y0s, y0f, y0t in self.elements:
            bi, bj = self.buses[i], self.buses[j]
            i1 = (V1[i] - V1[j]) * y1
            i2 = (V2[i] - V2[j]) * y2
            if y0s is not None:
                i0f = (V0[i] - V0[j]) * y0s
                i0t = -i0f
            else:
                i0f, i0t = V0[i] * y0f, V0[j] * y0t
            branches[brid] = (tc(bi, i0f, i1, i2), tc(bj, i0t, -i1, -i2))
        devices = {}
        for d in self.net.devices:
            if d.branch in branches:
                devices[d.id] = branches[d.branch][0 if d.end == "from" else 1]
        sources: dict[str, SourceCurrent] = {}
        for sid, kind, i, y1, y2, y0 in self.vsources:
            b = self.buses[i]
            cur = tc(b, -y0 * V0[i], y1 * (self.c - V1[i]), -y2 * V2[i])
            sources[sid] = SourceCurrent(sid, kind, cur)
        for inv in self.invs:
            b = self.buses[inv.i]
            k = self.ibase[b]
            pm = prospective.get(id(inv), inv.s * inv.pm)
            sources[inv.src.id] = SourceCurrent(
                inv.src.id, "inverter", tc(b, 0j, inv.a1, inv.a2), control=inv.control,
                rated_a=inv.rated_a, limit_a=inv.lim_pu * k, demand_a=pm * k, saturated=inv.sat,
            )
        volts = {b: (abs(V1[k]), abs(V2[k]), abs(V0[k])) for b, k in self.idx.items()}
        phasors = {}
        for b, k in self.idx.items():
            rot = cmath.exp(1j * (self.theta[b] - th0))
            phasors[b] = (complex(V1[k] * rot), complex(V2[k] / rot), complex(V0[k]))
        return FaultResult(
            mode=self.mode, case=self.case.value, bus=bus, fault_type=ft.value,
            fault_current_a=f_seq.max_phase_a, fault=f_seq, voltages_pu=volts,
            branch_currents=branches, device_currents=devices, source_currents=sources,
            iterations=iterations, voltage_phasors_pu=phasors,
        )


def solve_fault(network: Network, mode: str, case: Case | str, bus: str,
                fault_type: FaultType | str) -> FaultResult:
    """Solve one fault. For many faults in one mode, build a FaultSolver once."""
    return FaultSolver(network, mode, case).solve(bus, fault_type)


def fault_sweep(network: Network, mode: str, case: Case | str,
                fault_types: list[str] | None = None) -> list[FaultResult]:
    """Solve every fault type at every energised fault-study bus of a mode."""
    solver = FaultSolver(network, mode, case)
    types = fault_types or network.study.fault_types
    out = []
    for b in solver.buses:
        if not network.bus(b).fault_study:
            continue
        for ft in types:
            out.append(solver.solve(b, ft))
    return out
