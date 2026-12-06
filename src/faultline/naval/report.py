"""Run a naval scenario and format the results."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field

import numpy as np

from .. import __version__
from ..check import Report, check_network
from .adequacy import LineupResult, check_adequacy
from .pulse import LIMIT_SOURCES, MagazineResult, check_compliance, size_magazine
from .scenario import NavalScenario

__all__ = ["NavalReport", "run_scenario"]


@dataclass
class NavalReport:
    scenario: NavalScenario
    adequacy: list[LineupResult] = field(default_factory=list)
    magazines: list[MagazineResult] = field(default_factory=list)
    ac: Report | None = None
    dc: object | None = None  # faultline.dc.DCReport
    coupling: list[dict] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        ok = all(not lr.failures() and lr.intact_ok for lr in self.adequacy)
        ok &= all(m.compliant for m in self.magazines)
        if self.ac is not None:
            ok &= not self.ac.design_failures
        if self.dc is not None:
            ok &= self.dc.passed  # type: ignore[attr-defined]
        return ok

    def to_dict(self) -> dict:
        sc = self.scenario
        return {
            "faultline_version": __version__, "schema_version": sc.schema_version,
            "scenario": sc.name, "disclaimer": sc.disclaimer, "passed": self.passed,
            "references": sc.references, "assumptions": sc.assumptions,
            "limit_sources": LIMIT_SOURCES,
            "adequacy": [lr.to_dict() for lr in self.adequacy],
            "magazines": [m.to_dict() for m in self.magazines],
            "ac_protection": self.ac.to_dict() if self.ac else None,
            "dc_protection": self.dc.to_dict() if self.dc else None,  # type: ignore[attr-defined]
            "coupling": self.coupling,
        }

    def to_json(self) -> str:
        return json.dumps(_finite(self.to_dict()), indent=2)

    # ---------------------------------------------------------------- text
    def to_text(self) -> str:
        sc = self.scenario
        out = [f"naval scenario: {sc.name}"]
        if sc.disclaimer:
            out.append(f"note: {sc.disclaimer.strip()}")
        if self.adequacy:
            out.append("")
            out.append("generator-loss adequacy (N-k)")
            for lr in self.adequacy:
                f1, f2 = len(lr.failures(1)), len(lr.failures(2))
                out.append(f"  {lr.lineup}: {'+'.join(lr.generators)}, capacity "
                           f"{lr.capacity_kw / 1000:.1f} MW, demand {lr.demand_kw / 1000:.2f} MW"
                           f"{'' if lr.intact_ok else ' (OVERLOADED INTACT)'}; "
                           f"N-1 failures {f1}, N-2 failures {f2}")
                for c in lr.cases:
                    if c.verdict in ("vital unsupplied", "blackout risk") or (
                            len(c.lost) == 1 and c.verdict != "ok"):
                        out.append(f"    lose {'+'.join(c.lost):<9} {c.verdict:<17} {c.message}")
        if self.magazines:
            out.append("")
            out.append("MIL-STD-1399-300 pulse compliance and energy magazine")
            for m in self.magazines:
                r = m.without_magazine
                out.append(f"  {m.load}: peak {r.peak_load_kw:.0f} kW; deviation limit "
                           f"{'applies' if r.deviation_applies else 'does not apply'}; "
                           f"{'repetitive' if r.repetitive else 'infrequent'} pulses")
                kinds = sorted({p.kind for p in r.pulses})
                out.append(f"    pulses: {len(r.pulses)} ({', '.join(kinds)})")
                out.append(f"    without magazine: max deviation {r.max_deviation_kw:.1f} kW "
                           f"({'ok' if r.deviation_ok else 'FAIL'}), max ramp "
                           f"{r.max_ramp_kva_per_s:.0f} kVA/s vs {r.ramp_limit_kva_per_s:.0f} "
                           f"({'ok' if r.ramp_ok else 'FAIL'})")
                if m.compliant and m.with_magazine:
                    w = m.with_magazine
                    cyc = (f"{m.cycles_before_recharge:.0f}" if m.cycles_before_recharge
                           else "n/a")
                    out.append(f"    with magazine: tau {m.tau_s:.3f} s (alpha "
                               f"{m.alpha_rad_s:.2f} rad/s), max deviation "
                               f"{w.max_deviation_kw:.1f} kW, max ramp {w.max_ramp_kva_per_s:.0f} "
                               "kVA/s: ok")
                    out.append(f"    size (incl. margin): {m.power_kw:.0f} kW, energy swing "
                               f"{m.swing_wh:.0f} Wh; supercapacitor {m.sc_installed_wh:.0f} Wh "
                               f"installed, or battery {m.battery_installed_wh / 1000:.1f} kWh"
                               f"{' (set by C-rate)' if m.battery_power_limited else ''}")
                    out.append(f"    losses leave {m.non_restored_wh_per_cycle:.1f} Wh unrestored per "
                               f"profile: about {cyc} profiles before a recharge if the controller "
                               "has no state-of-charge term")
                else:
                    out.append("    with magazine: no time constant in the search range is "
                               "compliant")
        if self.ac is not None:
            a = self.ac
            out.append("")
            out.append(f"AC protection ({a.network}): {a.faults_solved} faults, {a.checks} rule "
                       f"checks, {len(a.design_failures)} failures")
            for m in a.modes:
                out.append(f"  mode {m.id}: {'PASS' if m.passes else 'FAIL'} "
                           f"({m.design_failures} failures)")
            for c in a.design_failures[:8]:
                out.append(f"    {c.severity:<13} {c.rule:<12} {c.mode:<16} {c.case:<7} "
                           f"{c.bus}/{c.fault_type}: {c.message}")
        if self.dc is not None:
            d = self.dc
            out.append("")
            out.append(f"DC protection ({d.system}): {d.faults_simulated} faults, "  # type: ignore[attr-defined]
                       f"{d.pulse_events} pulse events, "  # type: ignore[attr-defined]
                       f"{len([f for f in d.findings if f.severity != 'note'])} findings")  # type: ignore[attr-defined]
            for f in d.findings[:10]:  # type: ignore[attr-defined]
                out.append(f"    {f.severity:<22} {f.rule:<16} {f.mode} {f.case:<5} "
                           f"{f.location}: {f.message}")
            for s in d.signatures:  # type: ignore[attr-defined]
                out.append(f"    {s['device']:<9} pulse {s['pulse_peak_a']:.0f} A, "
                           f"{s['pulse_peak_didt_a_per_us']:.3f} A/us; weakest fault "
                           f"{s['fault_min_sustained_a']:.0f} A sustained, "
                           f"{s['fault_min_peak_didt_a_per_us']:.2f} "
                           f"A/us{'  FAULT LOOKS LIKE PULSE' if s['fault_looks_like_pulse'] else ''}")
        if self.coupling:
            out.append("")
            out.append("coupling: energy-magazine smoothing vs protection and MIL-STD-1399")
            out.append("  tau (s)  storage kW  front-end slope kW/s  deviation kW  ramp ok  "
                       "front-end di/dt A/ms  flags")
            for r in self.coupling:
                dev = r.get("mil_std_max_deviation_kw")
                out.append(f"  {r['tau_s']:<7}  {r['storage_peak_kw']:>10.0f}  "
                           f"{r['front_end_peak_ramp_kw_per_s']:>20.0f}  "
                           f"{'-' if dev is None else f'{dev:.1f}':>12}  "
                           f"{'-' if r.get('mil_std_ramp_ok') is None else ('yes' if r['mil_std_ramp_ok'] else 'NO'):>7}  "
                           f"{r['front_end_pulse_didt_a_per_ms']:>20.2f}  "
                           f"{'; '.join(r['flags']) or '-'}")
        out.append("")
        out.append(f"overall: {'PASS' if self.passed else 'FINDINGS (see above)'}")
        return "\n".join(out) + "\n"

    def to_markdown(self) -> str:
        return "# Faultline naval report\n\n```\n" + self.to_text() + "```\n"


def _finite(x):
    if isinstance(x, float):
        return x if math.isfinite(x) else None
    if isinstance(x, dict):
        return {k: _finite(v) for k, v in x.items()}
    if isinstance(x, list | tuple):
        return [_finite(v) for v in x]
    if isinstance(x, np.floating):
        return _finite(float(x))
    if isinstance(x, np.bool_):
        return bool(x)
    return x


def run_scenario(sc: NavalScenario, *, ac: bool = True, dc: bool = True) -> NavalReport:
    """Run every check the scenario has data for."""
    rep = NavalReport(sc)
    freq = sc.plant.frequency_hz if sc.plant else 60.0
    if sc.plant is not None:
        rep.adequacy = check_adequacy(sc.plant)
    if sc.pulse is not None:
        ps = sc.pulse
        rep.magazines = [size_magazine(ld, ps.supply_kva, freq, ps.limits, ps.magazine)
                         for ld in ps.loads]
    if ac and sc.ac_network() is not None:
        rep.ac = check_network(sc.ac_network())  # type: ignore[arg-type]
    if dc and sc.dc is not None:
        from ..dc import check_dc

        system = sc.dc_system()
        rep.dc = check_dc(system)
        rep.coupling = rep.dc.coupling  # type: ignore[attr-defined]
        if sc.pulse is not None and rep.coupling:
            _add_mil_std(rep.coupling, system, sc)
    return rep


def _add_mil_std(rows: list[dict], system, sc: NavalScenario) -> None:
    """Add MIL-STD-1399-300 columns: the front end's power is what the AC source sees."""
    from ..dc import quasi_static

    ps = sc.pulse
    assert ps is not None
    mode = system.modes[0].id
    fe = rows[0]["front_end"]
    ld = system.loads
    t_prof = max((max(b for _a, b, _v in x.steps) for x in ld if x.steps), default=1.0) + 1.0
    for r in rows:
        qs = quasi_static(system, mode, t_prof, smoothing={fe: r["tau_s"]})
        p = qs.smooth_kw[fe]
        peak = max(max(v for _a, _b, v in x.steps) for x in ld if x.steps)
        c = check_compliance(p, system.study.quasi_static_dt_s, ps.supply_kva, 1.0, ps.limits,
                             peak)
        r["mil_std_max_deviation_kw"] = round(c.max_deviation_kw, 1)
        r["mil_std_deviation_ok"] = c.deviation_ok or not c.deviation_applies
        r["mil_std_max_ramp_kva_per_s"] = round(c.max_ramp_kva_per_s, 1)
        r["mil_std_ramp_ok"] = c.ramp_ok
        if not r["mil_std_deviation_ok"]:
            r["flags"].append("MIL-STD deviation exceeded")
        if not c.ramp_ok:
            r["flags"].append("MIL-STD ramp exceeded")
