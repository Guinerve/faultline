import cmath
import math

import pytest

from faultline import ConvergenceError, FaultSolver, solve_fault

from .conftest import modified

U = 415.0


def hand_currents(case: str, bus: str) -> dict[str, float]:
    """Closed-form IEC 60909-style currents for examples/radial_hand.yaml (see validation.md)."""
    c, sk, rf = (1.10, 250, 1.0) if case == "max" else (0.95, 150, 1.24)
    zq = c * 0.415**2 / sk
    zq = complex(zq / math.sqrt(101), 10 * zq / math.sqrt(101))
    zt = 0.05 * 0.415**2 / 1.0
    zt = complex(zt / math.sqrt(37), 6 * zt / math.sqrt(37))
    zc1 = complex(0.0754 * rf, 0.0710) * 0.120
    zc0 = complex(0.3016 * rf, 0.2840) * 0.120
    z1 = zq + zt + (zc1 if bus == "DB" else 0)
    z0 = zt + (zc0 if bus == "DB" else 0)
    e = c * U / math.sqrt(3)
    return {"3ph": e / abs(z1), "LL": math.sqrt(3) * e / abs(2 * z1),
            "LG": 3 * e / abs(2 * z1 + z0)}


@pytest.mark.parametrize("case", ["max", "min"])
@pytest.mark.parametrize("bus", ["MSB", "DB"])
@pytest.mark.parametrize("ft", ["3ph", "LL", "LG"])
def test_radial_hand_calculation(hand_net, case, bus, ft):
    r = solve_fault(hand_net, "grid", case, bus, ft)
    assert r.fault_current_a == pytest.approx(hand_currents(case, bus)[ft], rel=1e-4)


def test_radial_device_currents(hand_net):
    s = FaultSolver(hand_net, "grid", "max")
    msb = s.solve("MSB", "3ph")
    assert msb.device_currents["Q2"].max_phase_a == pytest.approx(0, abs=1e-6)
    assert msb.device_currents["Q1"].max_phase_a == pytest.approx(msb.fault_current_a, rel=1e-6)
    db = s.solve("DB", "LG")
    for q in ("Q1", "Q2"):
        assert db.device_currents[q].max_phase_a == pytest.approx(db.fault_current_a, rel=1e-6)
    assert db.device_currents["Q2"].residual_a == pytest.approx(db.fault_current_a, rel=1e-6)
    # Dyn11: no zero-sequence current on the HV side
    assert db.branch_currents["TX1"][0].residual_a == pytest.approx(0, abs=1e-6)


def test_dyn_transformer_ll_fault_gives_2_1_1_on_hv(hand_net):
    r = solve_fault(hand_net, "grid", "max", "MSB", "LL")
    hv = sorted(r.branch_currents["TX1"][0].phases)
    assert hv[2] / hv[0] == pytest.approx(2.0, rel=1e-6)
    assert hv[1] / hv[0] == pytest.approx(1.0, rel=1e-6)


def test_ground_fault_without_zero_sequence_path_is_negligible():
    def strip(d):
        d["branches"][0]["vector_group"] = "Dy11"
    net = modified("radial_hand", strip)
    r = solve_fault(net, "grid", "max", "DB", "LG")
    assert r.fault_current_a < 1e-3


def test_inverter_respects_limit_in_every_island_fault(narara_net):
    lim = 2.0 * 422
    for case in ("max", "min"):
        s = FaultSolver(narara_net, "island", case)
        for bus in s.buses:
            for ft in ("3ph", "LL", "LG"):
                bess = s.solve(bus, ft).source_currents["BESS"]
                assert bess.current.max_phase_a <= lim * (1 + 1e-6)
                if bess.saturated:
                    assert bess.current.max_phase_a == pytest.approx(lim, rel=1e-6)
                    assert bess.demand_a > lim


def test_grid_forming_unsaturated_behind_large_impedance():
    def far(d):
        d["study"]["fault_resistance_ohm_max"] = 1.0
    net = modified("narara_like", far)
    r = solve_fault(net, "island", "max", "MSB", "3ph")
    bess = r.source_currents["BESS"]
    assert not bess.saturated
    assert bess.current.max_phase_a < 2 * 422
    assert bess.current.max_phase_a == pytest.approx(1.1 * U / math.sqrt(3) / 1.0, rel=0.02)


def test_bess_saturation_boundary_matches_published_0_27_ohm():
    """Brown 2025: the BESS trips if the impedance to the fault is below about 230 V / 844 A."""
    def with_r(r):
        def f(d):
            d["study"]["fault_resistance_ohm_min"] = r
        return modified("narara_like", f)
    # total impedance = BESS transformer (~0.011 ohm) + fault resistance
    assert solve_fault(with_r(0.25), "island", "min", "MSB", "3ph").source_currents["BESS"].saturated
    assert not solve_fault(with_r(0.28), "island", "min", "MSB", "3ph").source_currents[
        "BESS"].saturated


def _single_inverter(policy: str, control: str = "grid_forming", **ns):
    def f(d):
        d["study"]["fault_resistance_ohm_max"] = 0.0
        for s in d["sources"]:
            if s["id"] == "BESS":
                s["negative_sequence"] = {"policy": policy, **ns}
                s["control"] = control
                s["control_by_mode"] = {}
    return modified("setting_group_mismatch", f)


def test_negative_sequence_suppressed():
    net = _single_inverter("suppressed")
    r = solve_fault(net, "grid", "max", "DB", "LL")
    assert abs(r.source_currents["BESS"].current.i2) == pytest.approx(0, abs=1e-9)


def test_negative_sequence_ieee2800_leads_v2_by_90_degrees():
    net = _single_inverter("ieee2800", gain=2.0)
    r = solve_fault(net, "grid", "max", "DB", "LL")
    i2 = r.source_currents["BESS"].current.i2
    v2 = r.voltage_phasors_pu["BESS_BUS"][1]
    assert abs(v2) > 0.01
    lead = math.degrees(cmath.phase(i2 / v2))
    assert lead == pytest.approx(90.0, abs=1e-6)
    rated = 500 / (math.sqrt(3) * 0.415)
    bess = r.source_currents["BESS"]
    scale = 1.0 if not bess.saturated else None
    if scale is not None:
        assert abs(i2) == pytest.approx(2.0 * abs(v2) * rated, rel=1e-6)


def test_negative_sequence_aemo_ratio():
    net = _single_inverter("aemo", ratio=0.4)
    r = solve_fault(net, "grid", "max", "DB", "LL")
    cur = r.source_currents["BESS"].current
    assert abs(cur.i2) / abs(cur.i1) == pytest.approx(0.4, rel=1e-4)


@pytest.mark.parametrize("policy", ["suppressed", "aemo"])
def test_single_inverter_island_ll_fault_needs_negative_sequence(policy):
    """With one inverter and no other negative-sequence path, an LL fault forces I2 = -I1.

    A policy that cannot deliver |I2| = |I1| then has only the zero solution, so
    the fault draws almost no current. ieee2800 (an admittance) does deliver it.
    """
    weak = solve_fault(_single_inverter(policy, ratio=0.4), "island", "max", "DB", "LL")
    assert weak.fault_current_a < 1.0
    strong = solve_fault(_single_inverter("ieee2800", gain=2.0), "island", "max", "DB", "LL")
    assert strong.fault_current_a > 500


def test_grid_following_injects_reactive_current_up_to_limit(narara_net):
    r = solve_fault(narara_net, "grid", "max", "MSB", "3ph")
    bess = r.source_currents["BESS"]
    assert bess.control == "grid_following"
    assert bess.current.max_phase_a <= 2 * 422 * (1 + 1e-6)
    assert bess.current.max_phase_a > 0.5 * 422


def test_convergence_error_is_explicit(narara_net):
    s = FaultSolver(narara_net, "island", "max", max_iter=1)
    with pytest.raises(ConvergenceError, match="did not converge"):
        s.solve("NP01", "3ph")


def test_unenergised_bus_rejected(narara_net):
    from faultline import ModelError

    with pytest.raises(ModelError, match="not energised"):
        solve_fault(narara_net, "island", "max", "HV", "3ph")
