"""Faultline: a protection-coordination checker for inverter-dominated microgrids and ships.

Public API (stable for schema version 0.2; schema 0.1 files still load):

* :mod:`faultline.model`: :class:`Network`, :func:`load_network`,
  :func:`network_from_dict` and the element classes.
* :mod:`faultline.fault`: :func:`solve_fault`, :class:`FaultSolver`,
  :class:`FaultResult`, :class:`Case`, :class:`FaultType`.
* :mod:`faultline.check`: :func:`check_network`, :func:`passing_modes`,
  :class:`Report`, :class:`Counterexample`.
* :mod:`faultline.devices`: :func:`curve_for` and the generic curves.
* :mod:`faultline.naval` (v0.2): :func:`load_scenario`, :func:`run_scenario`,
  :func:`check_adequacy`, :func:`size_magazine`, :func:`check_compliance`.
* :mod:`faultline.dc` (v0.3 layer): :func:`dc_system_from_dict`, :func:`check_dc`,
  :func:`coupling_study`, :func:`simulate`.

The names below are re-exported here and are unchanged from 0.1, plus
``SUPPORTED_SCHEMA_VERSIONS``. ``SCHEMA_VERSION`` is now ``"0.2"``.
"""

__version__ = "0.2.0"

from .check import Counterexample, Report, check_network, passing_modes
from .fault import Case, ConvergenceError, FaultResult, FaultSolver, FaultType, solve_fault
from .model import (
    SCHEMA_VERSION,
    SUPPORTED_SCHEMA_VERSIONS,
    ModelError,
    Network,
    load_network,
    network_from_dict,
)

__all__ = [
    "SCHEMA_VERSION",
    "SUPPORTED_SCHEMA_VERSIONS",
    "Case",
    "ConvergenceError",
    "Counterexample",
    "FaultResult",
    "FaultSolver",
    "FaultType",
    "ModelError",
    "Network",
    "Report",
    "__version__",
    "check_network",
    "load_network",
    "network_from_dict",
    "passing_modes",
    "solve_fault",
]
