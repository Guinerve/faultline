"""DC layer: simulation sanity, device intervals, selectivity, pulse false trips, coupling."""

import copy
import math

import numpy as np
import pytest
import yaml

from faultline import ModelError
from faultline.dc import (
    SSCB,
    DCFuse,
    check_dc,
    coupling_study,
    dc_system_from_dict,
    device_interval,
    simulate,
)

from .conftest import EXAMPLES


@pytest.fixture(scope="module")
def zone_dict():
    return yaml.safe_load((EXAMPLES / "naval_type26_proxy.yaml").read_text())["dc"]


def zone(d, fn=None):
    d = copy.deepcopy(d)
    if fn:
        fn(d)
    return dc_system_from_dict(d)


def dev(d, dev_id):
    return next(x for x in d["devices"] if x["id"] == dev_id)


def single_feeder(**over):
    """One voltage converter, 10 mF bus, 40 m feeder to a load bus with 1 mF."""
    d = {
        "name": "single",
        "buses": [{"id": "M", "v_nom": 1000, "c_mf": 10}, {"id": "F", "v_nom": 1000, "c_mf": 1}],
        "branches": [{"id": "C", "from": "M", "to": "F", "length_m": 40, "r_mohm_per_m": 0.15,
                      "l_uh_per_m": 0.5}],
        "converters": [{"id": "S", "bus": "M", "role": "voltage", "rated_a": 500,
                        "current_limit_pu": 1.5, "uv_block_pu": None, "basis": "test"}],
        "loads": [{"id": "L", "bus": "F", "p_kw": 100, "basis": "test"}],
        "devices": [{"kind": "sscb", "id": "Q", "branch": "C", "i_trip_a": 1500, "basis": "test"}],
        "modes": [{"id": "n", "sources": ["S"]}],
    }
    d.update(over)
    return dc_system_from_dict(d)


# ------------------------------------------------------------------ simulation


def test_bolted_fault_initial_didt_is_v_over_l():
    s = single_feeder()
    tr = simulate(s, "n", fault_bus="F", r_fault=1e-3, t_end=200e-6, dt=0.5e-6)
    i = tr.branch_i["C"]
    # after the 1 mF load-end capacitor has collapsed (R C = 1 us) the cable sees
    # the full bus voltage across its loop inductance
    didt = (i[40] - i[20]) / (20 * tr.dt)
    v_over_l = 1000 / (40 * 0.5e-6)
    assert didt == pytest.approx(v_over_l, rel=0.05)


def test_converter_holds_its_current_limit_into_a_fault():
    s = single_feeder()
    tr = simulate(s, "n", fault_bus="M", r_fault=0.2, t_end=40e-3)
    assert tr.conv_i["S"][-1] == pytest.approx(750.0, rel=1e-3)
    # the 100 kW constant-power load turns into 200 A constant current below 0.5 pu
    assert tr.bus_v["M"][-1] == pytest.approx((750 - 200) * 0.2, rel=0.02)


def test_steady_state_is_held_without_events():
    s = single_feeder()
    tr = simulate(s, "n", t_end=2e-3)
    i = tr.branch_i["C"]
    assert np.ptp(i) < 0.5 and i[0] == pytest.approx(100.0, rel=0.02)


def test_step_too_long_is_rejected():
    s = single_feeder()
    with pytest.raises(ModelError, match="too long"):
        simulate(s, "n", t_end=1e-3, dt=1e-3)


# ------------------------------------------------------------------ device intervals


def test_sscb_interval_with_tolerances():
    d = SSCB(id="Q", branch="C", i_trip_a=1000, t_detect_us=10, t_interrupt_us=5, basis="t")
    dt = 1e-6
    i = np.concatenate([np.zeros(100), np.full(200, 1200.0)])
    iv = device_interval(d, i, dt)
    assert iv.t_min == pytest.approx(100e-6 + 7e-6, abs=1.5e-6)  # 8 us detect at the low end
    assert iv.t_max == pytest.approx(100e-6 + 11e-6 + 5e-6, abs=1.5e-6)
    # inside the pickup band: may trip, not sure to
    iv = device_interval(d, np.full(300, 1000.0), dt)
    assert math.isfinite(iv.t_min) and not math.isfinite(iv.t_max)


def test_directional_sscb_ignores_reverse_current():
    d = SSCB(id="Q", branch="C", i_trip_a=100, directional="forward", basis="t")
    iv = device_interval(d, np.full(100, -500.0), 1e-6)
    assert not math.isfinite(iv.t_min)


def test_fuse_i2t_interval_and_no_melt_at_load_current():
    f = DCFuse(id="F", branch="C", rating_a=63, i2t_melt_a2s=800, i2t_clear_a2s=2500, basis="t")
    dt = 1e-6
    iv = device_interval(f, np.full(1000, 5000.0), dt)
    assert iv.t_min == pytest.approx(800 * 0.9 / 5000**2, abs=1.5 * dt)
    assert iv.t_max == pytest.approx(2500 * 1.1 / 5000**2, abs=1.5 * dt)
    assert not math.isfinite(device_interval(f, np.full(1000, 60.0), dt).t_min)


# ------------------------------------------------------------------ zone checks


@pytest.fixture(scope="module")
def zone_report(zone_dict):
    return check_dc(zone(zone_dict), coupling=False)


def test_example_zone_findings(zone_report):
    rules = sorted({(f.rule, f.location) for f in zone_report.findings})
    assert rules == [("dc_selectivity", "DC_AUX2")]  # only the fuse below Q_AUX
    f = zone_report.findings[0]
    assert [x["id"] for x in f.devices] == ["F_AUX2", "Q_AUX"]
    assert f.detail["selectivity"] == "downstream"


def test_laser_feeder_is_selective_and_pulse_safe_known_pass(zone_report):
    assert not [f for f in zone_report.findings if "Q_LASER" in str(f.devices)]
    sig = next(s for s in zone_report.signatures if s["device"] == "Q_LASER")
    assert not sig["fault_looks_like_pulse"]
    assert sig["fault_min_peak_didt_a_per_us"] > 10 * sig["pulse_peak_didt_a_per_us"]


def test_fuse_made_selective_by_delaying_q_aux_known_pass(zone_dict):
    def fix(d):
        dev(d, "Q_AUX")["t_detect_us"] = 1200  # wait for the fuse (0.84 ms worst case)
        dev(d, "Q_ESS")["t_detect_us"] = 3000  # and keep the ESS breaker above Q_AUX
    rep = check_dc(zone(zone_dict, fix), coupling=False)
    assert not [f for f in rep.findings if f.rule == "dc_selectivity"]


def test_upstream_selectivity_across_a_bus_tie(zone_dict):
    """Split DC_MAIN with a bus-tie link. A fault on the laser side must open the
    tie before the ESS breaker on the healthy side."""
    def split(d):
        d["buses"].append({"id": "DC_MAIN_B", "v_nom": 1000, "c_mf": 10})
        d["branches"].append({"id": "TIE", "from": "DC_MAIN", "to": "DC_MAIN_B", "kind": "link",
                              "r_mohm": 0.05, "l_uh": 1.0, "bus_tie": True})
        for b in d["branches"]:
            if b["id"] == "L_ESS":
                b["to"] = "DC_MAIN_B"
        d["devices"].append({"kind": "sscb", "id": "Q_TIE", "branch": "TIE", "end": "to",
                             "i_trip_a": 700, "t_detect_us": 3000, "basis": "test"})
        d["study"]["coupling_fault_bus"] = None
    rep = check_dc(zone(zone_dict, split), coupling=False)
    up = [f for f in rep.findings if f.detail.get("selectivity") == "upstream"]
    # Q_TIE (3 ms) is slower than Q_ESS (1 ms): not selective towards the source
    assert any([x["id"] for x in f.devices] == ["Q_TIE", "Q_ESS"] for f in up)


def test_pulse_false_trip_on_overcurrent_known_fail(zone_dict):
    def tight(d):
        dev(d, "Q_LASER")["i_trip_a"] = 380  # just above the 333 A pulse
    rep = check_dc(zone(zone_dict, tight), coupling=False)
    f = [f for f in rep.findings if f.rule == "pulse_false_trip"]
    assert f and "Q_LASER" in f[0].message and "overcurrent pickup" in f[0].message


def test_pulse_looks_like_fault_on_didt_known_fail(zone_dict):
    def sensitive(d):
        dev(d, "Q_LASER")["didt_trip_a_per_us"] = 0.1  # the soft start rises at ~0.1 A/us
    rep = check_dc(zone(zone_dict, sensitive), coupling=False)
    f = [f for f in rep.findings if f.rule == "pulse_false_trip"]
    assert f and "a pulse looks like a fault" in f[0].message


def test_fault_looks_like_pulse_known_fail(zone_dict):
    """A 10 ohm fault on the main bus, and a laser with a faster soft start.

    The ESS breaker then sees less sustained current, and less di/dt, from the
    fault than from a legitimate pulse.
    """
    def weak(d):
        d["study"]["r_fault_high_ohm"] = 10.0
        next(x for x in d["loads"] if x["id"] == "LASER")["ramp_kw_per_ms"] = 300
    rep = check_dc(zone(zone_dict, weak), coupling=False)
    disc = [f for f in rep.findings if f.rule == "discrimination"]
    assert any(f.location == "Q_ESS" for f in disc)
    assert any(f.rule == "dc_sensitivity" for f in rep.findings)


def test_converter_blocks_before_isolation_known_fail(zone_dict):
    def slow(d):
        dev(d, "Q_LASER").update(t_detect_us=8000, didt_trip_a_per_us=None)
        for c in d["converters"]:
            c["uv_block_ms"] = 1.0
    rep = check_dc(zone(zone_dict, slow), coupling=False)
    blk = [f for f in rep.findings if f.rule == "converter_block"]
    assert blk and blk[0].location == "DC_LASER"


def test_meshed_dc_is_rejected(zone_dict):
    def loop(d):
        d["branches"].append({"id": "X", "from": "DC_LASER", "to": "DC_AUX", "length_m": 10,
                              "r_mohm_per_m": 0.2, "l_uh_per_m": 0.5})
    with pytest.raises(ModelError, match="radial"):
        check_dc(zone(zone_dict, loop), coupling=False)


# ------------------------------------------------------------------ coupling


def test_coupling_smoothing_moves_the_pulse_onto_storage(zone_dict):
    rows = coupling_study(zone(zone_dict))
    taus = [r["tau_s"] for r in rows]
    assert taus == sorted(taus)
    store = [r["storage_peak_kw"] for r in rows]
    slope = [r["front_end_peak_ramp_kw_per_s"] for r in rows]
    didt = [r["front_end_pulse_didt_a_per_ms"] for r in rows]
    assert store == sorted(store) and store[-1] > 300
    assert slope == sorted(slope, reverse=True) and didt == sorted(didt, reverse=True)
    # a power-scheduled front end does not feed a main-bus fault at any tau
    assert all(any("blind" in f for f in r["flags"]) for r in rows)
    # what the ESS breaker sees during the pulse grows with smoothing
    ess = [next(x for x in r["devices"] if x["device"] == "Q_ESS")["pulse_peak_a"] for r in rows]
    assert ess[-1] > ess[0]
