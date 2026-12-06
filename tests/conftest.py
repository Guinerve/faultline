import copy
from pathlib import Path

import pytest
import yaml

from faultline import load_network, network_from_dict

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"


def example_path(name: str) -> Path:
    return EXAMPLES / f"{name}.yaml"


def example_dict(name: str) -> dict:
    return yaml.safe_load(example_path(name).read_text())


def modified(name: str, fn) -> object:
    d = copy.deepcopy(example_dict(name))
    fn(d)
    return network_from_dict(d)


@pytest.fixture(scope="session")
def hand_net():
    return load_network(example_path("radial_hand"))


@pytest.fixture(scope="session")
def narara_net():
    return load_network(example_path("narara_like"))


@pytest.fixture(scope="session")
def mismatch_net():
    return load_network(example_path("setting_group_mismatch"))


@pytest.fixture(scope="session")
def narara_report(narara_net):
    from faultline import check_network

    return check_network(narara_net)


@pytest.fixture(scope="session")
def mismatch_report(mismatch_net):
    from faultline import check_network

    return check_network(mismatch_net)
