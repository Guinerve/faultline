"""Validation tests. Each number here is reported in docs/validation.md."""

import pytest

from faultline import FaultSolver, check_network
from faultline.devices import curve_for

from .conftest import modified

DISTRIBUTORS = {"NP01", "NP_MID", "NP_FAR"}
HOUSES = {"H1_MSB", "H1_DB", "H2_MSB", "H2_DB"}


# ---------------------------------------------------------------- calibration


def test_narara_calibrated_fault_levels(narara_net):
    s = FaultSolver(narara_net, "grid_bess_off", "max")
    assert s.solve("MSB", "3ph").fault_current_a == pytest.approx(18700, rel=0.002)
    assert s.solve("NP_FAR", "3ph").fault_current_a == pytest.approx(1500, rel=0.01)


# ----------------------------------------------- published qualitative result


def test_island_distributor_faults_lose_the_bess(narara_report):
    """Brown 2025: in island mode the BESS shuts down before the feeder MCCB clears."""
    surv = [c for c in narara_report.counterexamples
            if c.mode == "island" and c.rule == "source_survival"]
    assert {c.bus for c in surv} == DISTRIBUTORS
    for bus in DISTRIBUTORS:
        types = {c.fault_type for c in surv if c.bus == bus}
        assert {"3ph", "LL"} <= types
    for c in surv:
        assert c.severity == "supply lost"
        assert c.devices[0].id == "F1"
        assert c.devices[0].t_min > c.source.survival_s  # not even the fast edge is in time


def test_island_house_faults_clear_before_bess_shutdown(narara_report, narara_net):
    """Brown 2025: fuses and MCBs inside houses clear before the BESS overload time."""
    surv = [c for c in narara_report.counterexamples
            if c.mode == "island" and c.rule == "source_survival" and c.bus in HOUSES]
    assert surv == []
    s = FaultSolver(narara_net, "island", "max")
    for bus, dev in (("H1_DB", "MCB_H1"), ("H2_DB", "MCB_H2")):
        r = s.solve(bus, "3ph")
        bess = r.source_currents["BESS"]
        assert bess.saturated and bess.current.max_phase_a == pytest.approx(844, rel=1e-6)
        cur = r.device_currents[dev].max_phase_a
        assert curve_for(narara_net.device(dev)).interval(cur).t_max < 2.0


def test_island_distributor_bess_current_is_844_a(narara_net):
    s = FaultSolver(narara_net, "island", "min")
    for bus in DISTRIBUTORS:
        bess = s.solve(bus, "3ph").source_currents["BESS"]
        assert bess.saturated
        assert bess.current.max_phase_a == pytest.approx(844, rel=1e-6)


def test_grid_mode_has_no_supply_loss(narara_report):
    assert not [c for c in narara_report.counterexamples
                if c.mode != "island" and c.rule == "source_survival"]


def test_bess_curve_crosses_feeder_mccb_near_750_a(narara_net):
    bess = narara_net.source("BESS").overload_trip
    f1 = narara_net.device("F1")
    s = f1.settings["grid"]

    def crossing(f):
        lo, hi = 450.0, 844.0
        for _ in range(60):
            mid = (lo + hi) / 2
            lo, hi = (mid, hi) if f(mid) < bess.survival_time(mid / 422) else (lo, mid)
        return mid

    nominal = crossing(lambda i: s.tr_s * 36 / (i / s.ir_a) ** 2)
    c = curve_for(f1)
    slow, fast = crossing(lambda i: c.interval(i).t_max), crossing(lambda i: c.interval(i).t_min)
    assert nominal == pytest.approx(748, abs=2)
    assert 725 < slow < nominal < fast < 765


@pytest.mark.parametrize("tr", [1, 2, 3, 5, 10])
@pytest.mark.parametrize("isd", [3, 4, 6])
def test_island_result_is_robust_to_assumed_mccb_settings(tr, isd):
    def settings(d):
        for dev in d["devices"]:
            if dev["id"] == "F1":
                dev["settings"]["grid"].update(tr_s=tr, isd_x=isd)
    r = check_network(modified("narara_like", settings), modes=["island"],
                      fault_types=["3ph"])
    buses = {c.bus for c in r.counterexamples if c.rule == "source_survival"}
    assert buses == DISTRIBUTORS


def test_type_b_mcbs_reduce_island_house_failures(narara_report):
    """Brown 2025 suggests Type B MCBs can improve selectivity in LV microgrids."""
    def type_b(d):
        for dev in d["devices"]:
            if dev["kind"] == "mcb":
                dev["curve"] = "B"
    rb = check_network(modified("narara_like", type_b), modes=["island"])

    def house_failures(r):
        return [c for c in r.counterexamples if c.mode == "island" and c.bus in HOUSES]

    c_fail, b_fail = house_failures(narara_report), house_failures(rb)
    assert len(c_fail) == 9 and len(b_fail) == 5
    assert not [c for c in b_fail if "MCB_H2" in {d.id for d in c.devices}]


def test_iec_mcb_bound_creates_fuse_overlap_at_844_a():
    """With the IEC 60898-1 bound (0.1 s) instead of the paper's nominal 10 ms, the 63 A MCB
    and the generic 100 A gG fuse can no longer be shown selective at 844 A."""
    def iec(d):
        for dev in d["devices"]:
            if dev["kind"] == "mcb":
                dev["instantaneous_max_s"] = 0.1
    r = check_network(modified("narara_like", iec), modes=["island"], fault_types=["3ph"])
    pairs = {(c.devices[0].id, c.devices[1].id) for c in r.counterexamples
             if c.rule == "selectivity"}
    assert ("MCB_H1", "FU_H1") in pairs


# --------------------------------------------------------- setting-group demo


def test_mismatch_example_flags_only_the_unapplied_island_group(mismatch_report):
    r = mismatch_report
    assert [m.passes for m in r.modes] == [True, True]
    assert {(c.mode, tuple(c.groups)) for c in r.counterexamples} == {("island", ("grid",))}
    assert {c.bus for c in r.counterexamples} == {"SDB"}
