"""Faultline: a protection-coordination checker for inverter-dominated LV microgrids.

Public API (stable for schema version 0.1):

* :mod:`faultline.model`: :class:`Network`, :func:`load_network`,
  :func:`network_from_dict` and the element classes.
* :mod:`faultline.fault`: :func:`solve_fault`, :class:`FaultSolver`,
  :class:`FaultResult`, :class:`Case`, :class:`FaultType`.
* :mod:`faultline.check`: :func:`check_network`, :func:`passing_modes`,
  :class:`Report`, :class:`Counterexample`.
* :mod:`faultline.devices`: :func:`curve_for` and the generic curves.
"""

__version__ = "0.1.0"

from .check import Counterexample, Report, check_network, passing_modes
from .fault import Case, ConvergenceError, FaultResult, FaultSolver, FaultType, solve_fault
from .model import SCHEMA_VERSION, ModelError, Network, load_network, network_from_dict

__all__ = [
    "SCHEMA_VERSION",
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
