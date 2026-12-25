"""Regenerate every README figure from the real solver, checker and naval code.

Usage (from the repo root):

    uv run --group figures python scripts/make_figures.py
    uv run --group figures python scripts/make_figures.py --png /some/dir  # also PNG previews

Each figure is written twice, as ``assets/<name>-light.svg`` and
``assets/<name>-dark.svg``, for GitHub's light and dark themes. The README
switches between them with ``<picture>`` and ``prefers-color-scheme``.
Backgrounds are transparent. Text is drawn as paths, so every machine renders
the same glyphs (DejaVu Sans, bundled with matplotlib).

Every number on a figure comes from running Faultline. Nothing is typed in by
hand except axis limits, colours and wording. The script prints the numbers it
used, so a reviewer can compare them with the README.

The palette and sizes follow ``_owner-notes/visual-style.md`` in the parent
workspace (shared by faultline, hushgrid, boardcheck and protected-dispatch).
"""

from __future__ import annotations

import math
import sys
from dataclasses import dataclass
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch, Rectangle

from faultline import check_network, load_network, solve_fault
from faultline.check import SEVERITY_ORDER
from faultline.devices import curve_for
from faultline.naval import load_scenario, size_magazine
from faultline.naval.pulse import (
    centred_average,
    check_compliance,
    magazine_response,
    sample_steps,
)

ROOT = Path(__file__).resolve().parents[1]
EX = ROOT / "examples"
ASSETS = ROOT / "assets"

# --------------------------------------------------------------------- style

WIDTH_IN = 8.8  # 880 px at 100 dpi, the width of a GitHub README column
BASE_PT = 10.5


@dataclass(frozen=True)
class Theme:
    name: str
    ink: str  # primary text and lines
    muted: str  # secondary text, axis labels
    faint: str  # grid lines, spines
    neutral: str  # neutral data (other devices, bands)
    accent: str  # the repo accent (faultline: blue)
    accent_soft: str  # accent at low weight, for fills
    fail: str  # generic fail (Okabe-Ito vermillion)
    warn: str  # generic warn (Okabe-Ito orange)
    ok: str  # pass (Okabe-Ito bluish green)
    undecided: str  # grey for "curves cannot decide"
    # one colour per failing rule (Okabe-Ito), so a key can tell the rules apart
    survival: str
    sensitivity: str
    selectivity: str
    cell_text: str  # text on status-coloured cells (always dark)


LIGHT = Theme(
    name="light", ink="#1F2328", muted="#59636E", faint="#D1D9E0", neutral="#8C959F",
    accent="#0072B2", accent_soft="#0072B2", fail="#D55E00", warn="#E69F00", ok="#009E73",
    undecided="#B7BDC5", survival="#D55E00", sensitivity="#E69F00", selectivity="#F0E442",
    cell_text="#111111",
)
DARK = Theme(
    name="dark", ink="#E6EDF3", muted="#9198A1", faint="#3D444D", neutral="#8C959F",
    accent="#56B4E9", accent_soft="#56B4E9", fail="#D55E00", warn="#E69F00", ok="#009E73",
    undecided="#8C959F", survival="#D55E00", sensitivity="#E69F00", selectivity="#F0E442",
    cell_text="#111111",
)


def apply_theme(t: Theme) -> None:
    plt.rcdefaults()
    plt.rcParams.update({
        "font.family": "DejaVu Sans",
        "font.size": BASE_PT,
        "axes.titlesize": BASE_PT + 1,
        "axes.titleweight": "bold",
        "axes.titlelocation": "left",
        "axes.labelsize": BASE_PT,
        "axes.labelcolor": t.muted,
        "axes.edgecolor": t.faint,
        "axes.linewidth": 0.8,
        "axes.facecolor": "none",
        "axes.grid": True,
        "axes.axisbelow": True,
        "axes.spines.top": False,
        "axes.spines.right": False,
        "grid.color": t.faint,
        "grid.linewidth": 0.6,
        "grid.alpha": 0.8,
        "xtick.color": t.muted,
        "ytick.color": t.muted,
        "xtick.labelsize": BASE_PT - 1,
        "ytick.labelsize": BASE_PT - 1,
        "text.color": t.ink,
        "figure.facecolor": "none",
        "savefig.facecolor": "none",
        "savefig.transparent": True,
        "svg.fonttype": "path",
        "svg.hashsalt": "faultline",
        "legend.frameon": False,
    })


PREVIEW_DIR: Path | None = None  # set by --png DIR, for checking the figures by eye


def save(fig, name: str, t: Theme) -> Path:
    ASSETS.mkdir(exist_ok=True)
    path = ASSETS / f"{name}-{t.name}.svg"
    fig.savefig(path, format="svg", metadata={"Date": None, "Creator": None})
    if PREVIEW_DIR is not None:
        PREVIEW_DIR.mkdir(parents=True, exist_ok=True)
        bg = "#FFFFFF" if t.name == "light" else "#0D1117"
        fig.savefig(PREVIEW_DIR / f"{name}-{t.name}.png", dpi=100, facecolor=bg,
                    transparent=False)
    plt.close(fig)
    return path


def fmt_s(x: float) -> str:
    if x >= 10:
        return f"{x:.1f}".rstrip("0").rstrip(".")
    if x >= 1:
        return f"{x:.2f}".rstrip("0").rstrip(".")
    return f"{x:.3g}"


def log_amp_axis(ax, which: str = "x") -> None:
    fmt = matplotlib.ticker.FuncFormatter(lambda v, _p: f"{v:,.0f}")
    axis = ax.xaxis if which == "x" else ax.yaxis
    axis.set_major_formatter(fmt)
    axis.set_minor_formatter(matplotlib.ticker.NullFormatter())


def log_time_axis(ax, which: str = "y") -> None:
    def f(v, _p):
        if v >= 1:
            return f"{v:,.0f}"
        return f"{v:g}"
    axis = ax.yaxis if which == "y" else ax.xaxis
    axis.set_major_formatter(matplotlib.ticker.FuncFormatter(f))
    axis.set_minor_formatter(matplotlib.ticker.NullFormatter())


# ---------------------------------------------------------------------- data


def bisect(f, lo: float, hi: float, n: int = 80) -> float:
    """Root of a sign change of f on [lo, hi]."""
    flo = f(lo)
    for _ in range(n):
        mid = 0.5 * (lo + hi)
        if (f(mid) > 0) == (flo > 0):
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


@dataclass
class NararaData:
    net: object
    report: object
    rated_a: float
    limit_a: float
    survival_at_limit_s: float
    overload_points: list[tuple[float, float]]
    f1_at_limit: tuple[float, float]
    crossing_nominal_a: float
    crossing_fast_a: float
    crossing_slow_a: float
    pillar_fault_a: dict[str, float]
    mcb_at_limit: tuple[float, float]


def narara() -> NararaData:
    net = load_network(EX / "narara_like.yaml")
    report = check_network(net)
    bess = net.source("BESS")
    rated = bess.rated_current_a(0.415)
    limit = rated * bess.limit_pu("island")
    oc = bess.overload_trip
    f1 = curve_for(net.device("F1"), "grid")
    mcb = curve_for(net.device("MCB_H1"), "grid")
    s = net.device("F1").settings["grid"]

    # The witness rows the checker reports for island 3ph faults at the pillars.
    pillar = {}
    for bus in ("NP01", "NP_MID", "NP_FAR"):
        r = solve_fault(net, "island", "max", bus, "3ph")
        pillar[bus] = r.source_currents["BESS"].current.max_phase_a
    surv = [c for c in report.counterexamples
            if c.rule == "source_survival" and c.mode == "island" and c.fault_type == "3ph"]
    assert surv, "expected island 3ph source-survival counterexamples"
    w = surv[0]
    f1_iv = next(d for d in w.devices if d.id == "F1")

    def gap(edge):
        return lambda i: edge(i) - oc.survival_time(i / rated)

    nominal = bisect(gap(lambda i: s.tr_s * 36 / (i / s.ir_a) ** 2), 450.0, limit)
    fast = bisect(gap(lambda i: f1.interval(i).t_min), 450.0, limit)
    slow = bisect(gap(lambda i: f1.interval(i).t_max), 450.0, limit)
    mcb_iv = mcb.interval(limit)
    return NararaData(
        net=net, report=report, rated_a=rated, limit_a=limit,
        survival_at_limit_s=w.source.survival_s, overload_points=list(oc.points),
        f1_at_limit=(f1_iv.t_min, f1_iv.t_max), crossing_nominal_a=nominal,
        crossing_fast_a=fast, crossing_slow_a=slow, pillar_fault_a=pillar,
        mcb_at_limit=(mcb_iv.t_min, mcb_iv.t_max),
    )


# ------------------------------------------------------------------- figures


def fig_hero(d: NararaData, t: Theme):
    """BESS survival window against the feeder MCCB trip-time band (island mode)."""
    fig, ax = plt.subplots(figsize=(WIDTH_IN, 4.9), layout="constrained")
    net = d.net
    f1 = curve_for(net.device("F1"), "grid")
    x_lo, x_hi, top, bottom = 300.0, 3000.0, 5000.0, 0.01
    i = np.geomspace(x_lo, x_hi, 320)

    # feeder MCCB band; t_max is infinite inside the pickup band (may not trip)
    lo = np.array([f1.interval(x).t_min for x in i])
    hi = np.array([f1.interval(x).t_max for x in i])
    ok = np.isfinite(lo)
    hi_c = np.where(np.isfinite(hi), hi, top)
    ax.fill_between(i, np.clip(lo, bottom, top), np.clip(hi_c, bottom, top), where=ok,
                    color=t.ink, alpha=0.16, lw=0)
    ax.plot(i[ok], lo[ok], color=t.ink, lw=1.1)
    ax.plot(i[ok], np.where(np.isfinite(hi[ok]), hi[ok], np.nan), color=t.ink, lw=1.1)
    ax.text(1050, 30, "feeder MCCB F1 (330 A pickup):\nfastest and slowest trip,\n"
            "with pickup and time tolerances", color=t.ink, fontsize=BASE_PT - 1,
            ha="left", va="center")

    # BESS survival curve in amps up to its current limit. Above the limit the
    # current is clamped at 844 A, so every heavier fault lands on that point.
    oc = net.source("BESS").overload_trip
    ib = np.geomspace(d.overload_points[0][0] * d.rated_a, d.limit_a, 300)
    ax.plot(ib, [oc.survival_time(x / d.rated_a) for x in ib], color=t.accent, lw=2.6,
            solid_capstyle="butt")
    ax.plot([d.limit_a, d.limit_a], [d.survival_at_limit_s, bottom], color=t.accent, lw=2.0,
            ls=(0, (1, 1.6)))
    ax.text(560, 1500, "BESS overload withstand\n(time before it shuts down)", color=t.accent,
            fontsize=BASE_PT - 0.5, fontweight="bold", va="center")

    # the race at 844 A: the gap between BESS shutdown and the fastest MCCB trip
    t_off = d.survival_at_limit_s
    t_fast, t_slow = d.f1_at_limit
    ax.add_patch(Rectangle((d.limit_a / 1.045, t_off), d.limit_a * (1.045 - 1 / 1.045),
                           t_fast - t_off, facecolor=t.fail,
                           alpha=0.38 if t.name == "light" else 0.6, edgecolor=t.fail,
                           lw=1.4, zorder=4))
    ax.plot([d.limit_a], [t_off], "o", color=t.accent, ms=8, zorder=6)
    ax.annotate(
        f"supply lost\nBESS shuts down after {fmt_s(t_off)} s.\n"
        f"F1 needs {fmt_s(t_fast)} to {fmt_s(t_slow)} s at {d.limit_a:.0f} A.",
        xy=(d.limit_a / 1.045, math.sqrt(t_off * t_fast)), xytext=(318, 0.6),
        color=t.fail, fontsize=BASE_PT, fontweight="bold", va="center", ha="left",
        arrowprops={"arrowstyle": "-", "color": t.fail, "lw": 1.0, "shrinkA": 2, "shrinkB": 0,
                    "relpos": (0.3, 1.0)},
    )
    ax.annotate(
        f"island fault at any pillar: the BESS is held\nat its {d.limit_a:.0f} A limit "
        f"({net.source('BESS').limit_pu('island'):.1f} pu)",
        xy=(d.limit_a, 0.05), xytext=(1050, 0.05), color=t.accent,
        fontsize=BASE_PT - 1, va="center",
        arrowprops={"arrowstyle": "-", "color": t.accent, "lw": 0.8},
    )
    yc = oc.survival_time(d.crossing_nominal_a / d.rated_a)
    ax.plot([d.crossing_nominal_a], [yc], "o", ms=4.5, color=t.ink, zorder=6)
    ax.annotate(f"curves cross at {d.crossing_nominal_a:.0f} A", xy=(d.crossing_nominal_a, yc),
                xytext=(318, 8), color=t.ink, fontsize=BASE_PT - 1, ha="left",
                arrowprops={"arrowstyle": "-", "color": t.ink, "lw": 0.7})

    ax.set_xscale("log")
    ax.set_yscale("log")
    ax.set_xlim(x_lo, x_hi)
    ax.set_ylim(bottom, top)
    ax.xaxis.set_major_locator(matplotlib.ticker.FixedLocator([300, 500, 750, 1000, 2000, 3000]))
    ax.set_xlabel("Fault current (A RMS, 415 V side)")
    ax.set_ylabel("Time (s)")
    log_amp_axis(ax, "x")
    log_time_axis(ax, "y")
    ax.set_title("Narara-like microgrid, island mode: the battery quits before the feeder "
                 "breaker trips", color=t.ink)
    return fig


def fig_fault_levels(d: NararaData, t: Theme):
    """Three-phase max-case fault current at each bus, grid-tied against islanded."""
    net = d.net
    buses = ["MSB", "NP01", "NP_MID", "NP_FAR", "H1_MSB", "H1_DB", "H2_MSB", "H2_DB"]
    modes = ["grid_bess_off", "grid", "island"]
    vals = {m: [solve_fault(net, m, "max", b, "3ph").fault_current_a for b in buses]
            for m in modes}
    g, isl = vals["grid_bess_off"], vals["island"]
    fig, ax = plt.subplots(figsize=(WIDTH_IN, 3.9), layout="constrained")
    y = np.arange(len(buses))[::-1]
    for k in range(len(buses)):
        ax.plot([isl[k], g[k]], [y[k], y[k]], color=t.faint, lw=2.4, zorder=1)
        ax.text(g[k] * 1.07, y[k], f"{g[k]:,.0f} A", color=t.ink, fontsize=BASE_PT - 1.5,
                va="center")
    ax.scatter(g, y, s=52, color=t.ink, zorder=3, edgecolor="none")
    ax.scatter(isl, y, s=64, color=t.accent, zorder=3, edgecolor="none")
    ax.text(g[0], y[0] + 0.5, "grid-tied", color=t.ink, fontsize=BASE_PT - 1, ha="center",
            fontweight="bold")
    ax.text(isl[0], y[0] + 0.5, "islanded", color=t.accent, fontsize=BASE_PT - 1,
            ha="center", fontweight="bold")
    ax.text(isl[-1] * 1.06, y[-1] - 0.45,
            f"every bus: {min(isl):,.0f} A, the BESS limit "
            f"({net.source('BESS').limit_pu('island'):.1f} pu of {d.rated_a:.0f} A)",
            color=t.accent, fontsize=BASE_PT - 1.5, va="center")
    ax.set_yticks(y, buses)
    ax.set_xscale("log")
    ax.set_xlim(600, 40000)
    ax.set_ylim(-0.9, len(buses) - 0.2)
    ax.set_xlabel("Three-phase fault current, max case (A, log scale)")
    log_amp_axis(ax, "x")
    ax.grid(axis="y", visible=False)
    ax.tick_params(axis="y", length=0, colors=t.ink)
    ax.set_title(f"The same faults draw {min(g) / 1000:.1f} to {max(g) / 1000:.1f} kA "
                 f"grid-tied and {min(isl):,.0f} A islanded", color=t.ink)
    return fig, vals, buses


SEV_LABEL = {
    "supply lost": "survival", "uncleared": "sensitivity", "non-selective": "selectivity",
    "source lost": "source lost", "unproven": "unproven",
}


def sev_colour(sev: str | None, t: Theme) -> str:
    """Cell colour by rule: each failing rule has its own Okabe-Ito colour."""
    if sev is None:
        return t.ok
    return {
        "supply lost": t.survival, "source lost": t.survival, "uncleared": t.sensitivity,
        "non-selective": t.selectivity, "unproven": t.undecided,
    }[sev]


def matrix_cells(report, rows, buses):
    """rows: list of (mode, group). Worst severity and count per (row, bus)."""
    out = {}
    for r, (mode, g) in enumerate(rows):
        for c, bus in enumerate(buses):
            cx = [x for x in report.counterexamples
                  if x.mode == mode and x.bus == bus and g in x.groups]
            if not cx:
                out[r, c] = (None, 0)
                continue
            worst = min(cx, key=lambda x: SEVERITY_ORDER[x.severity])
            out[r, c] = (worst.severity, len(cx))
    return out


def draw_matrix(ax, cells, rows_labels, buses, t: Theme, title: str):
    nr, nc = len(rows_labels), len(buses)
    for (r, c), (sev, n) in cells.items():
        y = nr - 1 - r
        ax.add_patch(Rectangle((c + 0.04, y + 0.07), 0.92, 0.86, facecolor=sev_colour(sev, t),
                               edgecolor="none"))
        label = "pass" if sev is None else SEV_LABEL[sev]
        sub = "" if sev is None else f"{n} case" + ("s" if n != 1 else "")
        ax.text(c + 0.5, y + 0.6 if sub else y + 0.5, label, ha="center", va="center",
                color=t.cell_text, fontsize=BASE_PT - 2)
        if sub:
            ax.text(c + 0.5, y + 0.32, sub, ha="center", va="center", color=t.cell_text,
                    fontsize=BASE_PT - 3)
    ax.set_xlim(0, nc)
    ax.set_ylim(0, nr)
    ax.set_xticks(np.arange(nc) + 0.5, buses)
    ax.set_yticks(np.arange(nr) + 0.5, rows_labels[::-1])
    ax.xaxis.tick_top()
    ax.tick_params(length=0, colors=t.ink, labelsize=BASE_PT - 1.5)
    ax.grid(False)
    for s in ax.spines.values():
        s.set_visible(False)
    ax.set_title(title, color=t.ink, pad=22, fontsize=BASE_PT, loc="left")


def fig_verdicts(d: NararaData, mism_net, mism_report, t: Theme):
    buses = ["MSB", "NP01", "NP_MID", "NP_FAR", "H1_MSB", "H1_DB", "H2_MSB", "H2_DB"]
    rows = [("grid", "grid"), ("grid_bess_off", "grid"), ("island", "grid")]
    cells = matrix_cells(d.report, rows, buses)
    mb = [b.id for b in mism_net.buses if b.fault_study]
    mrows = [(m.id, g) for m in mism_net.modes for g in mism_net.setting_groups()]
    mcells = matrix_cells(mism_report, mrows, mb)
    fig = plt.figure(figsize=(WIDTH_IN, 6.2), layout="constrained")
    gs = fig.add_gridspec(3, 1, height_ratios=[3, 4, 1.25])
    ax1 = fig.add_subplot(gs[0])
    draw_matrix(ax1, cells, ["grid mode", "grid mode, BESS off", "island mode"], buses, t,
                "Narara-like microgrid: worst rule and number of cases per bus")
    ax2 = fig.add_subplot(gs[1])
    labels = []
    for m, g in mrows:
        intended = mism_net.mode(m).setting_group
        labels.append(f"{m} mode, {g} group" + (" (intended)" if g == intended else ""))
    draw_matrix(ax2, mcells, labels, mb, t,
                "Setting-group mismatch example: every mode with every active group")
    axk = fig.add_subplot(gs[2])
    axk.axis("off")
    key = [
        (t.survival, "survival", "a source quits before\nthe fault clears"),
        (t.sensitivity, "sensitivity", "no sure trip in 5 s\nat min-case current"),
        (t.selectivity, "selectivity", "upstream may trip\nbefore downstream"),
        (t.undecided, "unproven", "overlap below 0.1 s;\nneeds a maker table"),
        (t.ok, "pass", "nothing found in any\nfault type or case"),
    ]
    # drawn in figure coordinates so the key uses the full width
    tf = fig.transFigure
    for k, (c, name, txt) in enumerate(key):
        x = 0.02 + k * 0.196
        axk.add_patch(Rectangle((x, 0.083), 0.022, 0.03, facecolor=c, edgecolor="none",
                                transform=tf, clip_on=False))
        axk.text(x + 0.03, 0.098, name, transform=tf, fontweight="bold",
                 fontsize=BASE_PT - 1.5, va="center", color=t.ink)
        axk.text(x, 0.07, txt, transform=tf, fontsize=BASE_PT - 2.5, va="top",
                 color=t.muted, linespacing=1.3)
    return fig, cells, mcells


@dataclass
class PairExample:
    title: str
    verdict: str
    down: tuple[str, float, float]
    up: tuple[str, float, float]
    current_a: float


def tolerance_examples(d: NararaData) -> list[PairExample]:
    net, rep = d.net, d.report
    margin = net.study.selectivity_margin_s
    # pass: island 3ph fault at house 1 circuits, MCB against the service fuse
    r = solve_fault(net, "island", "max", "H1_DB", "3ph")
    ia = r.device_currents["MCB_H1"].max_phase_a
    m = curve_for(net.device("MCB_H1")).interval(ia)
    f = curve_for(net.device("FU_H1")).interval(r.device_currents["FU_H1"].max_phase_a)
    assert m.t_max + margin <= f.t_min, "expected a selective pair"
    out = [PairExample(f"island, 3ph at H1_DB, {ia:.0f} A", "selective",
                       ("MCB_H1", m.t_min, m.t_max), ("FU_H1", f.t_min, f.t_max), ia)]

    def from_cx(rule, severity, mode, case, bus, ft, title):
        c = next(x for x in rep.counterexamples
                 if (x.rule, x.severity, x.mode, x.case, x.bus, x.fault_type)
                 == (rule, severity, mode, case, bus, ft))
        dn, up = c.devices[0], c.devices[1]
        return PairExample(title.format(i=dn.current_a), severity,
                           (dn.id, dn.t_min, dn.t_max), (up.id, up.t_min, up.t_max),
                           dn.current_a)

    out.append(from_cx("selectivity", "non-selective", "island", "min", "H2_DB", "LG",
                       "island, LG at H2_DB, min case, {i:.0f} A"))
    out.append(from_cx("selectivity", "unproven", "island", "max", "H1_DB", "LG",
                       "island, LG at H1_DB, max case, {i:.0f} A"))
    return out


def fig_tolerance(examples: list[PairExample], margin: float, t: Theme):
    fig, axes = plt.subplots(len(examples), 1, figsize=(WIDTH_IN, 5.4), sharex=True,
                             layout="constrained")
    colour = {"selective": t.ok, "non-selective": t.selectivity, "unproven": t.undecided}
    # yellow text is unreadable on white, so the non-selective message uses ink
    text_colour = {"selective": t.ok, "non-selective": t.ink, "unproven": t.muted}
    words = {
        "selective": "selective: the slowest MCB time plus the {m} s margin is below the "
                     "fastest fuse time",
        "non-selective": "non-selective: the fuse may trip from {u} s, but the MCB may need "
                         "up to {d} s",
        "unproven": "unproven: the gap is {g} s, less than the {m} s margin, and curves "
                    "cannot decide below 0.1 s",
    }
    for ax, ex in zip(axes, examples, strict=True):
        dn_hi, up_lo = ex.down[2], ex.up[1]
        edge = dn_hi + margin
        if up_lo < edge:
            # yellow needs more weight than the other status colours to show
            ax.axvspan(up_lo, edge, color=colour[ex.verdict],
                       alpha=0.55 if ex.verdict == "non-selective" else 0.30, lw=0)
        else:
            ax.axvspan(edge, up_lo, color=colour[ex.verdict], alpha=0.22, lw=0)
        ax.axvline(edge, color=t.muted, lw=0.8, ls=(0, (2, 2)))
        for k, (dev, lo, hi) in enumerate((ex.up, ex.down)):
            yy = 1 - k
            c = t.accent if k == 1 else t.neutral
            ax.plot([lo, hi], [yy, yy], color=c, lw=9, solid_capstyle="butt")
            # keep the label clear of the shaded gap and of the margin line
            x_lab = max(hi * 1.2, max(up_lo, edge) * 1.12) if k == 1 else hi * 1.2
            ax.text(x_lab, yy, f"{dev}  {fmt_s(lo)} to {fmt_s(hi)} s", va="center",
                    color=t.ink, fontsize=BASE_PT - 1.5)
        ax.set_ylim(-0.6, 1.6)
        ax.set_yticks([1, 0], ["upstream", "downstream"])
        ax.tick_params(axis="y", length=0, colors=t.muted, labelsize=BASE_PT - 1.5)
        ax.grid(axis="y", visible=False)
        msg = words[ex.verdict].format(m=fmt_s(margin), u=fmt_s(up_lo), d=fmt_s(dn_hi),
                                       g=fmt_s(max(up_lo - dn_hi, 0)))
        ax.text(0, 1.3, ex.title, transform=ax.transAxes, color=t.ink, fontweight="bold",
                fontsize=BASE_PT - 0.5, va="bottom")
        ax.text(0, 1.06, msg, transform=ax.transAxes, color=text_colour[ex.verdict],
                fontsize=BASE_PT - 1.5, va="bottom")
    ax = axes[-1]
    ax.set_xscale("log")
    ax.set_xlim(1e-3, 300)
    ax.set_xlabel("Trip time (s, log scale). Each bar runs from the fastest to the slowest "
                  "possible trip.")
    log_time_axis(ax, "x")
    return fig


def fig_pipeline(d: NararaData, t: Theme):
    rep, net = d.report, d.net
    n_modes = len(net.modes)
    n_groups = max(1, len(net.setting_groups()))
    n_bus = sum(1 for b in net.buses if b.fault_study)
    n_ft = len(net.study.fault_types)
    fig, ax = plt.subplots(figsize=(WIDTH_IN, 3.7), layout="constrained")
    ax.set_xlim(0, 3)
    ax.set_ylim(0.05, 2.14)
    ax.axis("off")
    boxes = [
        ("1  Network YAML", ("buses, cables, transformers,\nsources, devices, modes,\n"
                            "setting groups"), (0, 1)),
        ("2  Enumerate", (f"{n_modes} modes x {n_groups} group x 2 cases\n"
                         f"x {n_bus} buses x {n_ft} fault types"), (1, 1)),
        ("3  Fault solver", ("sequence networks; inverters\nas current-limited sources\n"
                            f"{rep.faults_solved} faults solved"), (2, 1)),
        ("4  Trip-time intervals", ("every device returns\n[t_min, t_max] from its\n"
                                   "tolerance band"), (2, 0)),
        ("5  Rules", ("selectivity, sensitivity,\nsource survival\n"
                     f"{rep.checks} rule checks"), (1, 0)),
        ("6  Counterexamples", (f"{len(rep.counterexamples)} found, ranked, each with\n"
                               "currents, intervals, mode\nand group as witness"), (0, 0)),
    ]
    w, h = 0.84, 0.78
    centres = {}
    for k, (head, body, (cx, cy)) in enumerate(boxes):
        x0, y0 = cx + (1 - w) / 2, cy + (1 - h) / 2
        hi = k in (2, 5)
        ax.add_patch(FancyBboxPatch((x0, y0), w, h, boxstyle="round,pad=0,rounding_size=0.05",
                                    facecolor=t.accent if hi else "none",
                                    alpha=0.12 if hi else 1, edgecolor="none"))
        ax.add_patch(FancyBboxPatch((x0, y0), w, h, boxstyle="round,pad=0,rounding_size=0.05",
                                    facecolor="none", edgecolor=t.accent if hi else t.faint,
                                    lw=1.3))
        ax.text(x0 + 0.05, y0 + h - 0.1, head, fontweight="bold", color=t.ink,
                fontsize=BASE_PT, va="top")
        ax.text(x0 + 0.05, y0 + h - 0.3, body, color=t.muted, fontsize=BASE_PT - 1.5, va="top",
                linespacing=1.35)
        centres[k] = (cx + 0.5, cy + 0.5, x0, y0)
    order = [(0, 1), (1, 2), (2, 3), (3, 4), (4, 5)]
    for a, b in order:
        ax_, ay, ax0, ay0 = centres[a]
        bx, by, bx0, by0 = centres[b]
        if ay == by:
            if bx > ax_:
                p, q = (ax0 + w, ay), (bx0, by)
            else:
                p, q = (ax0, ay), (bx0 + w, by)
        else:
            p, q = (ax_, ay0), (bx, by0 + h)
        ax.add_patch(FancyArrowPatch(p, q, arrowstyle="-|>", mutation_scale=12, color=t.muted,
                                     lw=1.1, shrinkA=2, shrinkB=2))
    ax.text(0.08, 2.13, "How Faultline checks a network (counts from the Narara-like example)",
            fontweight="bold", color=t.ink, fontsize=BASE_PT + 1, va="top")
    return fig


def naval_data():
    sc = load_scenario(EX / "naval_type26_proxy.yaml")
    ps = sc.pulse
    load = next(x for x in ps.loads if x.id == "laser_100kW_class")
    freq = sc.plant.frequency_hz
    res = size_magazine(load, ps.supply_kva, freq, ps.limits, ps.magazine)
    dt = ps.magazine.dt_s
    tt, p = sample_steps(load.step_list(), dt)
    resp = magazine_response(p, dt, res.tau_s, ps.magazine.efficiency)
    w = ps.limits.deviation_window_s
    raw_dev = np.abs(p - centred_average(p, dt, w))
    mag_dev = np.abs(resp.p_source - centred_average(resp.p_source, dt, w))
    check = check_compliance(resp.p_source, dt, ps.supply_kva, load.pf, ps.limits,
                             float(p.max()))
    assert math.isclose(check.max_deviation_kw, res.with_magazine.max_deviation_kw)
    return {"sc": sc, "ps": ps, "load": load, "res": res, "t": tt, "p": p, "resp": resp,
            "raw_dev": raw_dev,
                "mag_dev": mag_dev, "dt": dt}


def fig_naval(nd, t: Theme):
    ps, res, load = nd["ps"], nd["res"], nd["load"]
    tt, p, resp = nd["t"], nd["p"], nd["resp"]
    raw, mag = res.without_magazine, res.with_magazine
    lim = ps.limits.deviation_kw
    fig = plt.figure(figsize=(WIDTH_IN, 5.0), layout="constrained")
    gs = fig.add_gridspec(2, 2, height_ratios=[3, 2], width_ratios=[3.1, 1])
    a1 = fig.add_subplot(gs[0, 0])
    a2 = fig.add_subplot(gs[1, 0], sharex=a1)
    at = fig.add_subplot(gs[:, 1])
    at.axis("off")
    # draw every 5th sample (10 ms); the limits and numbers use the full 2 ms trace
    span = (tt <= 19.0) & (np.arange(len(tt)) % 5 == 0)
    a1.fill_between(tt[span], 0, p[span], color=t.neutral, alpha=0.22, lw=0)
    a1.plot(tt[span], p[span], color=t.neutral, lw=1.0)
    a1.fill_between(tt[span], resp.p_source[span], p[span],
                    where=p[span] > resp.p_source[span], color=t.accent, alpha=0.22, lw=0)
    a1.plot(tt[span], resp.p_source[span], color=t.accent, lw=2.2)
    a1.text(9.5, load.electrical_kw + 12, f"laser draw: {load.electrical_kw:.0f} kW, "
            "5 s on, 5 s off", color=t.muted, fontsize=BASE_PT - 1.5, ha="center")
    i_lab = round(2.5 / nd["dt"])
    a1.annotate("generator side,\nwith magazine", xy=(2.5, resp.p_source[i_lab]),
                xytext=(3.05, 140), color=t.accent, fontsize=BASE_PT - 1.5, fontweight="bold",
                arrowprops={"arrowstyle": "-", "color": t.accent, "lw": 0.8})
    a1.set_ylabel("Power (kW)")
    a1.set_ylim(0, load.electrical_kw * 1.2)
    a1.tick_params(labelbottom=False)
    a1.set_title("100 kW-class laser: generator power with and without an energy magazine",
                 color=t.ink)

    a2.plot(tt[span], nd["raw_dev"][span], color=t.fail, lw=1.4)
    a2.plot(tt[span], nd["mag_dev"][span], color=t.accent, lw=1.8)
    a2.axhline(lim, color=t.ink, lw=1.0, ls=(0, (4, 3)))
    a2.text(9.6, lim + 6, f"limit {lim:.0f} kW", color=t.ink, ha="center",
            fontsize=BASE_PT - 1.5)
    a2.text(2.6, raw.max_deviation_kw * 0.95, "no magazine", color=t.fail,
            fontsize=BASE_PT - 1.5, fontweight="bold", va="top")
    a2.text(7.6, lim * 0.62, "with magazine", color=t.accent, fontsize=BASE_PT - 1.5,
            fontweight="bold", va="center")
    a2.set_ylabel("Deviation from 1 s\ncentred mean (kW)")
    a2.set_xlabel("Time (s), first 2 of 5 shots")
    a2.set_xlim(0, 19)
    a2.set_ylim(0, raw.max_deviation_kw * 1.12)

    rows = [  # (left text, right text, colour, style)
        ("MIL-STD-1399-300 check", "", t.ink, "head"),
        (f"Deviation, limit {lim:.0f} kW", "", t.muted, "sub"),
        ("without", f"{raw.max_deviation_kw:.0f} kW, fail", t.fail, "bold"),
        ("with", f"{mag.max_deviation_kw:.0f} kW, pass", t.accent, "bold"),
        (f"Ramp, limit {raw.ramp_limit_kva_per_s:.0f} kVA/s", "", t.muted, "sub"),
        ("without", f"{raw.max_ramp_kva_per_s:.0f} kVA/s, fail", t.fail, "bold"),
        ("with", f"{mag.max_ramp_kva_per_s:.0f} kVA/s, pass", t.accent, "bold"),
        ("Smallest compliant magazine", "", t.muted, "sub"),
        ("time constant", f"{res.tau_s:.2f} s", t.ink, "plain"),
        ("power", f"{res.power_kw:.0f} kW", t.ink, "plain"),
        ("energy swing", f"{res.swing_wh:.0f} Wh", t.ink, "plain"),
        ("supercapacitor", f"{res.sc_installed_wh:.0f} Wh", t.ink, "plain"),
    ]
    y = 0.98
    for left, right, c, style in rows:
        if style == "sub":
            y -= 0.035
        size = BASE_PT - 0.5 if style == "head" else BASE_PT - 1.5
        weight = "bold" if style in ("head", "bold") else "normal"
        at.text(0.02, y, left, transform=at.transAxes, color=c, va="top", fontsize=size,
                fontweight=weight)
        if right:
            at.text(0.98, y, right, transform=at.transAxes, color=c, va="top", ha="right",
                    fontsize=size, fontweight=weight)
        y -= 0.07
    return fig


# ---------------------------------------------------------------------- main


def main(argv: list[str]) -> int:
    global PREVIEW_DIR
    if len(argv) == 2 and argv[0] == "--png":
        PREVIEW_DIR = Path(argv[1])
    d = narara()
    mism_net = load_network(EX / "setting_group_mismatch.yaml")
    mism_report = check_network(mism_net)
    examples = tolerance_examples(d)
    nd = naval_data()
    margin = d.net.study.selectivity_margin_s

    written = []
    fl_vals = None
    for t in (LIGHT, DARK):
        apply_theme(t)
        written.append(save(fig_hero(d, t), "hero-island-race", t))
        fig, fl_vals, fl_buses = fig_fault_levels(d, t)
        written.append(save(fig, "fault-current-by-mode", t))
        fig, cells, mcells = fig_verdicts(d, mism_net, mism_report, t)
        written.append(save(fig, "verdict-matrix", t))
        written.append(save(fig_tolerance(examples, margin, t), "tolerance-intervals", t))
        written.append(save(fig_pipeline(d, t), "pipeline", t))
        written.append(save(fig_naval(nd, t), "naval-energy-magazine", t))

    # numbers used, for the README and for review
    print("Narara-like:")
    print(f"  BESS rated {d.rated_a:.0f} A, limit {d.limit_a:.0f} A, survives "
          f"{d.survival_at_limit_s:g} s at the limit")
    print(f"  F1 at {d.limit_a:.0f} A: [{d.f1_at_limit[0]:.2f}, {d.f1_at_limit[1]:.2f}] s")
    print(f"  crossing nominal {d.crossing_nominal_a:.0f} A, band "
          f"{d.crossing_slow_a:.0f} to {d.crossing_fast_a:.0f} A")
    print(f"  MCB_H1 at {d.limit_a:.0f} A: {d.mcb_at_limit}")
    print("  island pillar 3ph BESS current: "
          + ", ".join(f"{k} {v:.0f} A" for k, v in d.pillar_fault_a.items()))
    print(f"  report: {d.report.faults_solved} faults, {d.report.checks} checks, "
          f"{len(d.report.counterexamples)} counterexamples")
    print("  3ph max fault current by mode:")
    for m, v in fl_vals.items():
        print(f"    {m:14s} " + "  ".join(f"{b} {x:.0f}" for b, x in zip(fl_buses, v,
                                                                       strict=True)))
    print("  verdict cells (Narara):", {k: v for k, v in cells.items() if v[0]})
    print("  verdict cells (mismatch):", {k: v for k, v in mcells.items() if v[0]})
    for ex in examples:
        print(f"  pair {ex.verdict}: {ex.title}: {ex.down} vs {ex.up}")
    res = nd["res"]
    print("Naval 100 kW-class laser:")
    print(f"  tau {res.tau_s:.3f} s, power {res.power_kw:.0f} kW, swing {res.swing_wh:.0f} Wh")
    print(f"  without: dev {res.without_magazine.max_deviation_kw:.1f} kW, ramp "
          f"{res.without_magazine.max_ramp_kva_per_s:.0f} / "
          f"{res.without_magazine.ramp_limit_kva_per_s:.0f} kVA/s")
    print(f"  with: dev {res.with_magazine.max_deviation_kw:.1f} kW, ramp "
          f"{res.with_magazine.max_ramp_kva_per_s:.0f} kVA/s")
    for p in written:
        print(f"wrote {p.relative_to(ROOT)} ({p.stat().st_size / 1024:.0f} KiB)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
