"""Meshed (ring) modes and directional elements, schema 0.2."""

import copy

import pytest

from faultline import ModelError, check_network, network_from_dict, solve_fault
from faultline.check import device_direction

from .conftest import example_dict

CABLE = {"length_m": 100, "r1_ohm_per_km": 0.10, "x1_ohm_per_km": 0.08,
         "r0_ohm_per_km": 0.40, "x0_ohm_per_km": 0.32}


def _unit(dev_id, branch, end, tsd, directional):
    return {"kind": "mccb", "id": dev_id, "branch": branch, "end": end, "in_a": 630,
            "directional": directional,
            "settings": {"normal": {"ir_a": 400, "tr_s": 20, "isd_x": 4, "tsd_s": tsd}}}


def ring(directional: bool = True) -> dict:
    """Textbook single-source ring A-B-C-D-A with opposite time grading.

    Clockwise (A->B->C->D): QAB_A 0.9 s, QBC_B 0.5 s, QCD_C 0.25 s, QDA_D 0.1 s.
    Counter-clockwise: QDA_A 0.9 s, QCD_D 0.5 s, QBC_C 0.25 s, QAB_B 0.1 s.
    The source-end units are non-directional. The others look into their cable.
    """
    fwd = "forward" if directional else None
    buses = [{"id": "A", "kv": 0.415, "fault_study": False}] + [
        {"id": b, "kv": 0.415} for b in "BCD"]
    branches = [dict(kind="cable", id=i, **{"from": f, "to": t}, **CABLE)
                for i, f, t in (("AB", "A", "B"), ("BC", "B", "C"), ("CD", "C", "D"),
                                ("DA", "D", "A"))]
    devices = [
        _unit("QAB_A", "AB", "from", 0.9, None),
        _unit("QAB_B", "AB", "to", 0.1, fwd),
        _unit("QBC_B", "BC", "from", 0.5, fwd),
        _unit("QBC_C", "BC", "to", 0.25, fwd),
        _unit("QCD_C", "CD", "from", 0.25, fwd),
        _unit("QCD_D", "CD", "to", 0.5, fwd),
        _unit("QDA_D", "DA", "from", 0.1, fwd),
        _unit("QDA_A", "DA", "to", 0.9, None),
    ]
    return {
        "schema_version": "0.2", "name": "ring", "buses": buses, "branches": branches,
        "sources": [{"kind": "grid", "id": "GRID", "bus": "A", "sk_mva": 20, "sk_min_mva": 15}],
        "devices": devices,
        "modes": [{"id": "closed", "sources": ["GRID"], "setting_group": "normal"},
                  {"id": "open_DA", "sources": ["GRID"], "open": ["DA"],
                   "setting_group": "normal"}],
    }


def test_ring_is_meshed_and_solver_splits_current():
    net = network_from_dict(ring())
    assert not net.is_radial("closed") and net.is_radial("open_DA")
    r = solve_fault(net, "closed", "max", "C", "3ph")
    # symmetric ring: the two paths to C carry the same current
    i_ab = r.branch_currents["AB"][0].max_phase_a
    i_da = r.branch_currents["DA"][0].max_phase_a
    assert i_ab == pytest.approx(i_da, rel=1e-6)
    assert i_ab + i_da == pytest.approx(r.fault_current_a, rel=1e-3)


def test_device_direction_from_solver():
    net = network_from_dict(ring())
    r = solve_fault(net, "closed", "max", "B", "3ph")
    assert device_direction(net, r, "QAB_A") == "forward"   # A feeds B through AB
    assert device_direction(net, r, "QAB_B") == "reverse"   # current enters B from AB
    assert device_direction(net, r, "QBC_C") == "forward"   # the long way round, C -> B
    assert device_direction(net, r, "QBC_B") == "reverse"
    r_lg = solve_fault(net, "closed", "min", "B", "LG")
    assert device_direction(net, r_lg, "QCD_D") == "forward"


def test_directional_ring_passes_known_pass():
    rep = check_network(network_from_dict(ring(directional=True)))
    assert rep.passed, [c.message for c in rep.counterexamples[:3]]
    assert rep.passing_modes() == ["closed", "open_DA"]
    assert rep.schema_version == "0.2"


def test_non_directional_ring_fails_known_fail():
    rep = check_network(network_from_dict(ring(directional=False)), modes=["closed"])
    sel = [c for c in rep.counterexamples if c.rule == "selectivity"]
    assert sel
    pairs = {(c.bus, c.devices[0].id, c.devices[1].id) for c in sel}
    # fault at B fed the long way round: QBC_C (0.25 s) and QCD_C (0.25 s, now
    # non-directional) see the same current, so the bus C to D section opens too.
    assert ("B", "QBC_C", "QCD_C") in pairs
    assert ("D", "QCD_C", "QBC_C") in pairs
    # fault at C: the 0.1 s unit at B on AB (meant for faults towards A) trips
    # before QBC_C, the fastest unit nearer the fault on that path (0.25 s).
    # It can trip below 0.1 s, so 'unproven'.
    assert ("C", "QBC_C", "QAB_B") in pairs
    assert {c.severity for c in sel} == {"non-selective", "unproven"}


def test_wrong_direction_setting_is_found():
    d = ring()
    for dev in d["devices"]:
        if dev["id"] == "QBC_C":
            dev["directional"] = "reverse"
    rep = check_network(network_from_dict(d), modes=["closed"])
    # QBC_C now looks back into bus C. For a fault at D, fed the long way round
    # (A -> B -> C -> D), it sees its set direction and trips with QCD_C.
    assert not rep.passed
    pairs = {(c.bus, c.devices[0].id, c.devices[1].id) for c in rep.counterexamples}
    assert pairs == {("D", "QCD_C", "QBC_C")}


def test_schema_01_still_rejects_loops_and_directional():
    d = ring(directional=False)
    d["schema_version"] = "0.1"
    for dev in d["devices"]:
        dev.pop("directional")
    net = network_from_dict(d)
    with pytest.raises(ModelError, match="radial"):
        check_network(net, modes=["closed"])
    assert check_network(net, modes=["open_DA"]).faults_solved > 0
    d2 = ring(directional=True)
    d2["schema_version"] = "0.1"
    with pytest.raises(ModelError, match="schema_version 0.2"):
        network_from_dict(d2)


def test_radial_results_identical_under_schema_02(narara_report):
    d = copy.deepcopy(example_dict("narara_like"))
    d["schema_version"] = "0.2"
    rep = check_network(network_from_dict(d))
    a = [c.to_dict() for c in narara_report.counterexamples]
    b = [c.to_dict() for c in rep.counterexamples]
    assert a == b
    assert rep.faults_solved == narara_report.faults_solved
    assert rep.checks == narara_report.checks


def test_meshed_inverter_survival_needs_every_path_open():
    """A BESS on bus C of the ring. It shuts down after 0.3 s at its limit.

    For a fault at B, its current reaches B by two paths. The far path is
    cleared by QAB_A at 0.9 s nominal, so the BESS is lost first.
    """
    d = ring()
    d["sources"].append({"kind": "inverter", "id": "BESS", "bus": "C",
                         "control": "grid_forming", "sn_kva": 300, "current_limit_pu": 1.5,
                         "overload_trip": {"points": [[1.1, 0.3]]}})
    d["modes"][0]["sources"].append("BESS")
    rep = check_network(network_from_dict(d), modes=["closed"])
    surv = [c for c in rep.counterexamples if c.rule == "source_survival"]
    assert surv and all(c.source.id == "BESS" for c in surv)
    assert any(c.bus == "B" for c in surv)
