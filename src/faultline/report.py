"""Plain-text and Markdown rendering of a :class:`~faultline.check.Report`."""

from __future__ import annotations

import math

from .check import Counterexample, Report

__all__ = ["to_markdown", "to_text"]


def _t(x: float) -> str:
    if x is None or not math.isfinite(x):
        return "inf"
    if x >= 100:
        return f"{x:.0f}"
    return f"{x:.3g}"


def _iv(d) -> str:
    return f"[{_t(d.t_min)}, {_t(d.t_max)}]"


def _groups(c: Counterexample) -> str:
    gs = ",".join(str(g) for g in c.groups if g is not None) or "-"
    return gs + (" *" if c.mismatch else "")


def _witness(c: Counterexample) -> str:
    parts = [f"{d.id} {d.current_a:.0f} A {_iv(d)}" for d in c.devices[:3]]
    if len(c.devices) > 3:
        parts.append(f"+{len(c.devices) - 3} more")
    if c.source is not None:
        s = c.source
        parts.insert(0, f"{s.id} {s.current_a:.0f} A survives {_t(s.survival_s)} s")
    return "; ".join(parts) or "-"


def _rows(report: Report, top: int | None) -> list[list[str]]:
    rows = []
    for k, c in enumerate(report.counterexamples[: top or None], 1):
        rows.append([
            str(k), c.severity, c.rule, c.mode, _groups(c), c.case,
            f"{c.bus}/{c.fault_type}", f"{c.fault_current_a:.0f}",
            _t(c.shortfall_s), _witness(c),
        ])
    return rows


_HEAD = ["#", "severity", "rule", "mode", "group", "case", "fault", "I_f (A)", "short (s)",
         "witness (current, trip interval in s)"]


def _summary_lines(report: Report) -> list[str]:
    lines = [
        f"network: {report.network}",
        f"faults solved: {report.faults_solved}, rule checks: {report.checks}",
        (f"counterexamples: {len(report.counterexamples)} "
        f"({len(report.design_failures)} under the intended group, "
        f"{len(report.mismatch_failures)} only under a mismatched group)"),
    ]
    for m in report.modes:
        status = "PASS" if m.passes else "FAIL"
        extra = "" if m.passes_all_groups else (
            f", {m.mismatch_failures} more if the wrong group is active")
        lines.append(f"  mode {m.id} (intended group {m.intended_group or '-'}): {status}, "
                     f"{m.design_failures} failures{extra}")
    lines.append("passing modes: " + (", ".join(report.passing_modes()) or "none"))
    return lines


def to_text(report: Report, top: int | None = 20) -> str:
    """A fixed-width table for the terminal."""
    out = _summary_lines(report)
    if report.passed:
        out.append("All checks passed.")
        return "\n".join(out) + "\n"
    rows = _rows(report, top)
    widths = [max(len(_HEAD[i]), *(len(r[i]) for r in rows)) for i in range(len(_HEAD) - 1)]
    fmt = "  ".join(f"{{:<{w}}}" for w in widths) + "  {}"
    out.append("")
    out.append(fmt.format(*_HEAD))
    out.append(fmt.format(*("-" * w for w in widths), "-" * 10))
    out += [fmt.format(*r) for r in rows]
    if top and len(report.counterexamples) > top:
        out.append(f"... {len(report.counterexamples) - top} more in the JSON and Markdown reports")
    out.append("* = fails only when a setting group other than the intended one is active")
    return "\n".join(out) + "\n"


def to_markdown(report: Report, top: int | None = None) -> str:
    """A Markdown report with a summary, the ranked table and full witnesses."""
    md = [f"# Faultline report: {report.network}", ""]
    md += [f"- {line.strip()}" for line in _summary_lines(report)]
    md += ["", ("Curves are generic, from public standards' device classes, not product curves. "
           "This is a screening check in the phasor domain, not a signed protection study."), ""]
    if report.assumptions:
        md += ["## Assumptions in the input", ""]
        md += [f"- {a}" for a in report.assumptions]
        md.append("")
    if report.passed:
        md += ["All checks passed.", ""]
        return "\n".join(md)
    md += ["## Ranked counterexamples", "",
           "| " + " | ".join(_HEAD) + " |", "|" + "---|" * len(_HEAD)]
    for r in _rows(report, top):
        md.append("| " + " | ".join(x.replace("|", "/") for x in r) + " |")
    md += ["", "`*` = fails only when a setting group other than the intended one is active.", "",
           "## Witnesses", ""]
    for k, c in enumerate(report.counterexamples[: top or None], 1):
        md.append(f"### {k}. {c.rule}: {c.mode}, {c.case} case, {c.fault_type} fault at {c.bus}")
        md.append("")
        md.append(f"- {c.message}")
        md.append(f"- requirement: `{c.requirement}`; shortfall {_t(c.shortfall_s)} s")
        md.append(f"- active group(s): {_groups(c)}; intended: {c.intended_group or '-'}")
        md.append(f"- fault current: {c.fault_current_a:.0f} A")
        if c.source:
            s = c.source
            md.append(f"- source {s.id}: {s.current_a:.0f} A (limit {_t(s.limit_a)} A, demand "
                      f"{_t(s.demand_a)} A, saturated {s.saturated}), survives {_t(s.survival_s)} s")
        for d in c.devices:
            grp = f", group {d.group}" if d.group else ""
            md.append(f"- {d.id} ({d.kind}{grp}): {d.current_a:.0f} A phase, "
                      f"{d.residual_a:.0f} A residual, trips in {_iv(d)} s")
        md.append("")
    return "\n".join(md)
