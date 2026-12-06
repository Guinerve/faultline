"""Command-line interface: ``faultline check``, ``faultline faults``, ``faultline modes``."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import __version__
from .check import check_network
from .fault import ConvergenceError, fault_sweep
from .model import ModelError, load_network
from .report import to_markdown, to_text


def _cmd_check(args: argparse.Namespace) -> int:
    net = load_network(args.network)
    report = check_network(net, modes=args.mode or None)
    print(to_text(report, top=args.top), end="")
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = Path(args.network).stem
    jpath = out_dir / f"{stem}.faultline.json"
    mpath = out_dir / f"{stem}.faultline.md"
    jpath.write_text(report.to_json() + "\n", encoding="utf-8")
    mpath.write_text(to_markdown(report), encoding="utf-8")
    print(f"wrote {jpath} and {mpath}")
    failures = report.design_failures if args.ignore_mismatch else report.counterexamples
    return 1 if failures else 0


def _cmd_faults(args: argparse.Namespace) -> int:
    net = load_network(args.network)
    modes = args.mode or [m.id for m in net.modes]
    for mode in modes:
        for case in args.case:
            print(f"mode {mode}, case {case}")
            for r in fault_sweep(net, mode, case):
                devs = ", ".join(f"{k} {v.max_phase_a:.0f}" for k, v in r.device_currents.items()
                                 if v.max_phase_a >= net.study.min_current_a)
                srcs = ", ".join(
                    f"{k} {v.current.max_phase_a:.0f}{' (limited)' if v.saturated else ''}"
                    for k, v in r.source_currents.items())
                print(f"  {r.bus:<12} {r.fault_type:<3} {r.fault_current_a:>9.0f} A | "
                      f"sources: {srcs} | devices: {devs or '-'}")
    return 0


def _cmd_modes(args: argparse.Namespace) -> int:
    net = load_network(args.network)
    report = check_network(net)
    for m in report.modes:
        print(f"{m.id}: {'pass' if m.passes else 'fail'} under intended group "
              f"{m.intended_group or '-'}; "
              f"{'pass' if m.passes_all_groups else 'fail'} under all groups")
    print("passing modes:", ", ".join(report.passing_modes()) or "none")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="faultline", description=__doc__)
    p.add_argument("--version", action="version", version=f"faultline {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("check", help="run all checks and write JSON and Markdown reports")
    c.add_argument("network")
    c.add_argument("--mode", action="append", help="check only this mode (repeatable)")
    c.add_argument("--out-dir", default="faultline-report", help="report directory")
    c.add_argument("--top", type=int, default=20, help="rows to print (0 = all)")
    c.add_argument("--ignore-mismatch", action="store_true",
                   help="exit 0 if only mismatched-group failures exist")
    c.set_defaults(func=_cmd_check)

    f = sub.add_parser("faults", help="print fault currents per bus, source and device")
    f.add_argument("network")
    f.add_argument("--mode", action="append")
    f.add_argument("--case", action="append", choices=["max", "min"])
    f.set_defaults(func=_cmd_faults)

    m = sub.add_parser("modes", help="list which modes pass all checks")
    m.add_argument("network")
    m.set_defaults(func=_cmd_modes)

    args = p.parse_args(argv)
    if getattr(args, "case", None) is None and args.cmd == "faults":
        args.case = ["max", "min"]
    if getattr(args, "top", None) == 0:
        args.top = None
    try:
        return args.func(args)
    except (ModelError, ConvergenceError, FileNotFoundError) as exc:
        print(f"faultline: error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
