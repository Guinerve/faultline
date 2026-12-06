import math

import pytest

from faultline import ModelError, load_network, network_from_dict
from faultline.model import OverloadCurve

from .conftest import EXAMPLES, example_dict

NETWORK_EXAMPLES = [p for p in sorted(EXAMPLES.glob("*.yaml"))
                    if "kind: naval_scenario" not in p.read_text()]


@pytest.mark.parametrize("path", NETWORK_EXAMPLES, ids=lambda p: p.stem)
def test_examples_load_and_round_trip(path):
    net = load_network(path)
    again = network_from_dict(net.to_dict())
    assert again.to_dict() == net.to_dict()


def test_json_input(tmp_path, hand_net):
    import json

    p = tmp_path / "net.json"
    p.write_text(json.dumps(hand_net.to_dict()))
    assert load_network(p).name == hand_net.name


def test_schema_version_is_enforced():
    d = example_dict("radial_hand")
    d["schema_version"] = "9.9"
    with pytest.raises(ModelError, match="schema_version"):
        network_from_dict(d)


def test_duplicate_ids_rejected():
    d = example_dict("radial_hand")
    d["devices"][1]["id"] = "Q1"
    with pytest.raises(ModelError, match="duplicate id"):
        network_from_dict(d)


def test_unknown_references_rejected():
    d = example_dict("radial_hand")
    d["branches"][1]["to"] = "NOWHERE"
    with pytest.raises(ModelError, match="unknown bus"):
        network_from_dict(d)
    d = example_dict("radial_hand")
    d["modes"][0]["sources"] = ["GHOST"]
    with pytest.raises(ModelError, match="unknown source"):
        network_from_dict(d)


def test_cable_between_voltage_levels_rejected():
    d = example_dict("radial_hand")
    d["branches"][1]["from"] = "HV"
    with pytest.raises(ModelError, match="use a transformer"):
        network_from_dict(d)


def test_island_without_voltage_forming_source_rejected():
    d = example_dict("narara_like")
    for s in d["sources"]:
        if s["id"] == "BESS":
            s["control_by_mode"] = {"island": "grid_following"}
    with pytest.raises(ModelError, match="no grid, genset or grid-forming"):
        network_from_dict(d)


def test_trip_unit_default_group_and_lookup(mismatch_net):
    q2 = mismatch_net.device("Q2")
    assert q2.group_for("island") == "island"
    assert q2.group_for("grid") == "grid"
    assert q2.group_for("not-a-group") == "grid"
    q3 = mismatch_net.device("Q3")
    assert q3.group_for("island") == "grid"
    assert mismatch_net.setting_groups() == ["grid", "island"]


def test_topology_helpers(narara_net):
    assert "TX_LV" not in narara_net.energised_buses("island")
    assert "HV" in narara_net.energised_buses("grid")
    steps = narara_net.path("island", "BESS_INV", "H2_DB")
    assert [s[0] for s in steps][-2:] == ["SVC2", "H2_MAIN"]
    assert narara_net.is_radial("grid")


def test_overload_curve_interpolation():
    c = OverloadCurve(points=[(1.4, 300.0), (2.0, 2.0)])
    assert math.isinf(c.survival_time(1.2))
    assert c.survival_time(1.4) == pytest.approx(300.0)
    assert c.survival_time(2.0) == pytest.approx(2.0)
    assert c.survival_time(3.0) == pytest.approx(2.0)
    mid = c.survival_time(math.sqrt(1.4 * 2.0))
    assert mid == pytest.approx(math.sqrt(300.0 * 2.0))
    with pytest.raises(ValueError):
        OverloadCurve(points=[(2.0, 2.0), (1.4, 300.0)])
