"""Naval layer: generator-loss adequacy, MIL-STD-1399-300 pulse checks, energy magazine.

All plant data in examples are public proxies or labelled assumptions. See
``docs/naval.md``. Nothing here is program data or a class-society approval.
"""

from .adequacy import LineupResult, LossCase, check_adequacy
from .pulse import (
    LIMIT_SOURCES,
    ComplianceResult,
    MagazineResult,
    check_compliance,
    classify_pulses,
    magazine_response,
    size_magazine,
)
from .report import NavalReport, run_scenario
from .scenario import NavalScenario, load_scenario, scenario_from_dict

__all__ = [
    "LIMIT_SOURCES",
    "ComplianceResult",
    "LineupResult",
    "LossCase",
    "MagazineResult",
    "NavalReport",
    "NavalScenario",
    "check_adequacy",
    "check_compliance",
    "classify_pulses",
    "load_scenario",
    "magazine_response",
    "run_scenario",
    "scenario_from_dict",
    "size_magazine",
]
