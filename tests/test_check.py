import json
import math

import pytest

from faultline import ModelError, check_network, passing_modes
from faultline.check import SEVERITY_ORDER
from faultline.cli import main

from .conftest import example_path, modified


def test_hand_network_passes(hand_net):
    r = check_network(hand_net)
    assert r.passed
    assert r.faults_solved == 12  # 2 buses x 3 types x 2 cases
    assert r.passing_modes() == ["grid"]


def test_overlapping_settings_give_a_selectivity_counterexample():
    def overlap(d):
        q1 = d["devices"][0]["settings"]["normal"]
        q1["tsd_s"] = 0.05  # upstream ST now overlaps downstream instantaneous
    r = check_network(modified("radial_hand", overlap))
    sel = [c for c in r.counterexamples if c.rule == "selectivity"]
    assert sel, "expected a selectivity failure"
    c = sel[0]
    assert [d.id for d in c.devices] == ["Q2", "Q1"]
    down, up = c.devices
    assert down.t_max + 0.05 > up.t_min
    assert c.shortfall_s == pytest.approx(down.t_max + 0.05 - up.t_min)
    assert c.bus == "DB" and c.mode == "grid" and not c.mismatch
    assert c.severity == "unproven"  # upstream may trip below 0.1 s: curves cannot decide


def test_time_domain_overlap_is_non_selective():
    def overlap(d):
        q2 = d["devices"][1]["settings"]["normal"]
        q2.update(ii_x=None, isd_x=30, tr_s=30)  # downstream clears only on slow LT
    r = check_network(modified("radial_hand", overlap))
    sev = {c.severity for c in r.counterexamples if c.rule == "selectivity"}
    assert "non-selective" in sev


def test_sensitivity_failure_when_pickup_too_high():
    def blind(d):
        q2 = d["devices"][1]["settings"]["normal"]
        q2.update(ir_a=400, tr_s=30, isd_x=None, ii_x=None)
        d["study"]["max_clearing_time_s"] = 0.3  # Q1 needs up to 0.36 s
    r = check_network(modified("radial_hand", blind))
    sens = [c for c in r.counterexamples if c.rule == "sensitivity"]
    assert sens and all(c.case == "min" for c in sens)
    assert any(c.bus == "DB" for c in sens)


def test_mismatch_counterexamples_and_passing_modes(mismatch_report, mismatch_net):
    r = mismatch_report
    assert r.design_failures == []
    assert len(r.mismatch_failures) == 6
    for c in r.mismatch_failures:
        assert c.mode == "island" and c.groups == ["grid"] and c.intended_group == "island"
        assert c.rule == "source_survival" and c.severity == "supply lost"
        assert c.devices[0].id == "Q2" and c.devices[0].group == "grid"
        assert c.source.id == "BESS" and c.source.saturated
        assert c.devices[0].t_max > c.source.survival_s
    assert r.passing_modes() == ["grid", "island"]
    assert r.passing_modes(include_mismatch=True) == ["grid"]
    assert passing_modes(mismatch_net) == ["grid", "island"]


def test_ranking_puts_design_failures_first(narara_report):
    keys = [(c.mismatch, SEVERITY_ORDER[c.severity]) for c in narara_report.counterexamples]
    assert keys == sorted(keys)


def test_identical_failures_merge_across_groups():
    def add_groups(d):
        for dev in d["devices"]:
            if dev["id"] == "CB9":  # not in service in island mode
                g = dev["settings"]["grid"]
                dev["settings"] = {"grid": g, "spare": dict(g)}

    r = check_network(modified("narara_like", add_groups), modes=["island"])
    survival = [c for c in r.counterexamples if c.rule == "source_survival"]
    assert survival and all(sorted(c.groups) == ["grid", "spare"] for c in survival)


def test_report_json_is_valid_and_finite(narara_report):
    text = narara_report.to_json()
    data = json.loads(text)
    assert "Infinity" not in text and "NaN" not in text
    assert data["summary"]["counterexamples"] == len(narara_report.counterexamples)
    first = data["counterexamples"][0]
    for key in ("rule", "mode", "groups", "case", "bus", "fault_type", "devices", "requirement"):
        assert key in first


def test_meshed_mode_rejected_by_checker():
    def mesh(d):
        d["branches"].append({"kind": "cable", "id": "TIE", "from": "MSB", "to": "NP_FAR",
                              "length_m": 100, "r1_ohm_per_km": 0.125, "x1_ohm_per_km": 0.071,
                              "r0_ohm_per_km": 0.5, "x0_ohm_per_km": 0.284})
    net = modified("narara_like", mesh)
    with pytest.raises(ModelError, match="radial"):
        check_network(net, modes=["island"])
    # the fault solver itself handles the loop
    from faultline import solve_fault

    assert solve_fault(net, "island", "max", "NP_MID", "3ph").fault_current_a > 0


def test_cli_exit_codes(tmp_path, capsys):
    out = str(tmp_path)
    assert main(["check", str(example_path("radial_hand")), "--out-dir", out]) == 0
    assert (tmp_path / "radial_hand.faultline.json").exists()
    assert (tmp_path / "radial_hand.faultline.md").exists()
    assert main(["check", str(example_path("setting_group_mismatch")), "--out-dir", out]) == 1
    assert main(["check", str(example_path("setting_group_mismatch")), "--out-dir", out,
                 "--ignore-mismatch"]) == 0
    assert main(["check", str(tmp_path / "missing.yaml"), "--out-dir", out]) == 2
    md = (tmp_path / "setting_group_mismatch.faultline.md").read_text()
    assert "Ranked counterexamples" in md and "grid *" in md
    assert main(["modes", str(example_path("setting_group_mismatch"))]) == 0
    assert "passing modes: grid, island" in capsys.readouterr().out
    assert main(["faults", str(example_path("radial_hand")), "--case", "max"]) == 0


def test_shortfall_is_finite_or_inf(narara_report):
    for c in narara_report.counterexamples:
        assert c.shortfall_s > 0 or math.isinf(c.shortfall_s)


def test_overlap_between_min_and_max_cases_is_found():
    """The pair passes at both case currents but overlaps inside the MCB magnetic band."""
    def build(d):
        d["buses"].append({"id": "FAR", "kv": 0.415})
        d["branches"].append({"kind": "switch", "id": "MCB_SW", "from": "DB", "to": "FAR"})
        d["branches"][1]["length_m"] = 255
        d["branches"][1].update(r1_ohm_per_km=1.15, x1_ohm_per_km=0.08,
                                r0_ohm_per_km=4.6, x0_ohm_per_km=0.32)
        d["devices"][1]["settings"]["normal"] = {"ir_a": 300, "tr_s": 0.5}
        d["devices"].append({"kind": "mcb", "id": "MCB", "branch": "MCB_SW", "rating_a": 63,
                             "curve": "C"})
        d["study"]["fault_resistance_ohm_min"] = 0.45
        d["study"]["fault_types"] = ["3ph"]
    net = modified("radial_hand", build)
    r = check_network(net)
    far = [c for c in r.counterexamples if c.bus == "FAR" and c.rule == "selectivity"]
    assert [c.case for c in far] == ["between"]
    down, up = far[0].devices
    assert (down.id, up.id) == ("MCB", "Q2")
    assert 315 <= down.current_a <= 630  # inside the Type C magnetic band
