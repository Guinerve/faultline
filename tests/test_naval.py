"""Naval layer: generator-loss adequacy, MIL-STD-1399-300 checks, energy magazine."""

import copy
import itertools
import json

import numpy as np
import pytest
import yaml

from faultline import ModelError
from faultline.cli import main
from faultline.naval import (
    check_adequacy,
    check_compliance,
    classify_pulses,
    load_scenario,
    run_scenario,
    scenario_from_dict,
    size_magazine,
)
from faultline.naval.pulse import centred_average, lowpass, sample_steps
from faultline.naval.scenario import LimitSpec, MagazineSpec, PulseLoad
from faultline.naval.validation import TABLE1_STEPS, oriti_comparison

from .conftest import EXAMPLES

NAVAL = EXAMPLES / "naval_type26_proxy.yaml"


@pytest.fixture(scope="module")
def scenario():
    return load_scenario(NAVAL)


@pytest.fixture(scope="module")
def naval_dict():
    return yaml.safe_load(NAVAL.read_text())


@pytest.fixture(scope="module")
def adequacy(scenario):
    return {r.lineup: r for r in check_adequacy(scenario.plant)}


# ------------------------------------------------------------------ scenario


def test_scenario_needs_basis_labels(naval_dict):
    d = copy.deepcopy(naval_dict)
    d["plant"]["generators"][0]["basis"] = " "
    with pytest.raises(ModelError, match="basis"):
        scenario_from_dict(d)
    d = copy.deepcopy(naval_dict)
    d["kind"] = "network"
    with pytest.raises(ModelError, match="naval_scenario"):
        scenario_from_dict(d)


def test_embedded_network_is_schema_02_and_meshed(scenario):
    net = scenario.ac_network()
    assert net.schema_version == "0.2"
    assert not net.is_radial("cruise_4dg_ring") and net.is_radial("cruise_4dg_split")


# ------------------------------------------------------------------ adequacy


def test_four_diesel_cruise_survives_n1_known_pass(adequacy):
    r = adequacy["cruise_4dg"]
    assert r.intact_ok and not r.failures(1) and not r.failures(2)
    c = next(c for c in r.cases if c.lost == ["DG1"])
    assert c.verdict == "semi-vital shed"
    assert c.vital_unsupplied_kw == 0
    assert c.shed_kw["hvac_main"] == pytest.approx(700)


def test_economy_two_diesel_line_up_is_the_type45_trap_known_fail(adequacy):
    r = adequacy["cruise_2dg_economy"]
    f = r.failures(1)
    assert {tuple(c.lost) for c in f} == {("DG1",), ("DG2",)}
    c = f[0]
    assert c.verdict == "blackout risk"
    # steady state is just possible (vital 3 MW on one 3 MW set) ...
    assert c.vital_unsupplied_kw == 0 and c.capacity_kw == 3000
    # ... but the slow loads still connected in the window overload the survivor
    assert c.window_load_kw > c.overload_limit_kw


def test_gas_turbine_trip_onto_one_diesel_fails_and_two_diesels_pass(adequacy):
    one = next(c for c in adequacy["ifep_gta_1dg"].cases if c.lost == ["GTA"])
    two = next(c for c in adequacy["ifep_gta_2dg"].cases if c.lost == ["GTA"])
    assert one.verdict == "blackout risk"
    assert two.passed and two.verdict == "semi-vital shed"
    assert two.supplied_kw["propulsion_motors"] == pytest.approx(3000)  # limited, not shed


def test_vital_unsupplied_when_capacity_below_vital(scenario):
    plant = scenario.plant.model_copy(deep=True)
    plant.lineups[0].demand = {"combat_system": 9000}
    r = {x.lineup: x for x in check_adequacy(plant)}["cruise_4dg"]
    worst = r.failures(1)[0]
    assert worst.verdict == "vital unsupplied"
    # vital load is now 2000 + 9000 = 11000 kW; three diesels give 9000 kW
    assert worst.vital_unsupplied_kw == pytest.approx(11000 - 9000)


def test_n2_loss_of_both_sets_is_reported(adequacy):
    c = next(c for c in adequacy["codlog_sprint_2dg"].cases if len(c.lost) == 2)
    assert c.verdict == "vital unsupplied" and not c.survivors


# --------------------------------------------------------------- MIL-STD-1399


def test_pulse_classification_window():
    lim = LimitSpec()
    steps = [(0, 1, 10), (1, 1.005, 300), (1.005, 3, 10), (3, 8, 300), (8, 20, 10),
             (20, 35, 300), (35, 40, 10)]
    kinds = [p.kind for p in classify_pulses(steps, 60.0, lim)]
    assert kinds == ["sub-cycle", "pulse", "load change"]  # 5 ms, 5 s, 15 s
    p = classify_pulses(steps, 60.0, lim)[1]
    # magnitude = average in the pulse minus average over the same span before it;
    # the 5 ms blip at 300 kW sits in that span: 300 - (10 + 0.005*300 + 1.995*10) / 3
    assert p.magnitude_kw == pytest.approx(300 - (10 + 1.5 + 19.95) / 3)


def test_centred_average_and_deviation_of_a_step():
    dt = 0.001
    _, p = sample_steps([(0, 5, 0.0), (5, 10, 100.0)], dt)
    dev = np.abs(p - centred_average(p, dt, 1.0))
    assert dev.max() == pytest.approx(50.0, abs=0.2)  # a step deviates by half its size


def test_raw_laser_fails_and_magazine_passes(scenario):
    ps = scenario.pulse
    big = next(x for x in ps.loads if x.id == "laser_100kW_class")
    m = size_magazine(big, ps.supply_kva, 60.0, ps.limits, ps.magazine)
    raw = m.without_magazine
    assert not raw.passed and not raw.deviation_ok and not raw.ramp_ok  # known fail
    assert raw.max_deviation_kw == pytest.approx((333.33 - 20) / 2, rel=0.01)
    assert m.compliant and m.with_magazine.passed  # known pass
    assert m.with_magazine.max_deviation_kw <= 50.0
    # smallest compliant tau: the previous grid point is not compliant
    k = [r["tau_s"] for r in m.sweep].index(round(m.tau_s, 4))
    assert k > 0 and not m.sweep[k - 1]["compliant"]
    assert m.sc_installed_wh == pytest.approx(m.swing_wh / 0.75 * 1.1)


def test_small_laser_passes_ramp_but_fails_deviation(scenario):
    ps = scenario.pulse
    small = next(x for x in ps.loads if x.id == "laser_50kW_class")
    m = size_magazine(small, ps.supply_kva, 60.0, ps.limits, ps.magazine)
    assert m.without_magazine.ramp_ok and not m.without_magazine.deviation_ok
    assert m.tau_s < 0.643  # needs less smoothing than the 100 kW class


def test_deviation_limit_applicability():
    lim = LimitSpec()
    dt = 0.01
    _, p = sample_steps([(0, 2, 0.0), (2, 4, 90.0), (4, 6, 0.0)], dt)
    c = check_compliance(p, dt, 1000, 1.0, lim, peak_load_kw=90)
    assert not c.deviation_applies and c.passed  # below 100 kW: limit does not apply
    _, p = sample_steps([(0, 2, 0.0), (2, 4, 2500.0), (4, 6, 0.0)], dt)
    c = check_compliance(p, dt, 100000, 1.0, lim, peak_load_kw=2500)
    assert not c.deviation_applies and c.ramp_ok


def test_no_compliant_tau_is_reported():
    load = PulseLoad(id="x", electrical_kw=1500, standby_kw=0,
                     profile={"shots": 2, "on_s": 2, "off_s": 2}, basis="test")
    m = size_magazine(load, 100.0, 60.0, LimitSpec(),
                      MagazineSpec(tau_max_s=0.5, tau_points=5, dt_s=0.01))
    assert not m.compliant and m.tau_s is None


# --------------------------------------------------------------- Oriti 2023


def test_oriti_table1_profile_is_15_s():
    assert TABLE1_STEPS[0][0] == 0 and TABLE1_STEPS[-1][1] == 15
    assert all(a[1] == b[0] for a, b in itertools.pairwise(TABLE1_STEPS))


def test_oriti_fig4_fig5_reproduced():
    r = oriti_comparison()
    assert r["raw_profile_max_deviation_kw"] > 50  # Fig. 4: the raw profile leaves the band
    assert r["alpha_pi_max_deviation_kw"] < 50  # Fig. 5: alpha = pi rad/s is compliant
    assert r["alpha_pi_peak_storage_kw"] == pytest.approx(156, abs=2)  # largest step


def test_oriti_fig8_within_stated_tolerance():
    rows = {r["alpha"]: r for r in oriti_comparison()["fig8"]}
    for a, r in rows.items():
        assert abs(r["peak_error_pct"]) <= 10, r
        if a >= 0.3:
            assert abs(r["nre_error_pct"]) <= 25, r
    assert rows[0.2]["nre_error_pct"] < -35  # the one point we do not reproduce
    # both decrease with alpha, as in the paper
    keys = sorted(rows)
    assert rows[keys[0]]["model_nre_wh"] > rows[keys[-1]]["model_nre_wh"]


def test_lowpass_exact_step_response():
    dt = 0.001
    y = lowpass(np.ones(1000), dt, 0.1, y0=0.0)
    assert y[99] == pytest.approx(1 - np.exp(-1.0), rel=1e-3)


# --------------------------------------------------------------- full run, CLI


def test_run_scenario_results(scenario):
    r = run_scenario(scenario)
    assert not r.passed
    assert r.ac.passing_modes() == ["cruise_4dg_ring", "cruise_4dg_split"]
    assert [c.bus for c in r.ac.design_failures] == ["SWBD_P"]
    taus = [row["tau_s"] for row in r.coupling]
    assert taus == [0.0, 0.01, 0.05, 0.32, 1.0]
    ok = [row["mil_std_deviation_ok"] and row["mil_std_ramp_ok"] for row in r.coupling]
    assert ok == [False, False, False, False, True]
    di = [row["front_end_pulse_didt_a_per_ms"] for row in r.coupling]
    assert di == sorted(di, reverse=True)  # more smoothing, less di/dt upstream
    data = json.loads(r.to_json())
    assert data["passed"] is False and data["limit_sources"]["ramp_window"]["status"].startswith(
        "assumption")


def test_cli_naval(tmp_path, capsys):
    assert main(["naval", str(NAVAL), "--out-dir", str(tmp_path), "--no-dc"]) == 1
    out = capsys.readouterr().out
    assert "generator-loss adequacy" in out and "blackout risk" in out
    assert (tmp_path / "naval_type26_proxy.naval.json").exists()
    assert main(["dc", str(NAVAL)]) == 1
    assert "dc_selectivity" in capsys.readouterr().out
