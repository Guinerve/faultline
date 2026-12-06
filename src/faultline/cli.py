"""Command-line interface.

``faultline check``, ``faultline faults``, ``faultline modes`` (AC networks);
``faultline naval`` (naval scenarios); ``faultline dc`` (a DC zone file).
"""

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


def _cmd_naval(args: argparse.Namespace) -> int:
    from .naval import load_scenario, run_scenario

    sc = load_scenario(args.scenario)
    rep = run_scenario(sc, ac=not args.no_ac, dc=not args.no_dc)
    print(rep.to_text(), end="")
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = Path(args.scenario).stem
    jpath = out_dir / f"{stem}.naval.json"
    mpath = out_dir / f"{stem}.naval.md"
    jpath.write_text(rep.to_json() + "\n", encoding="utf-8")
    mpath.write_text(rep.to_markdown(), encoding="utf-8")
    print(f"wrote {jpath} and {mpath}")
    return 0 if rep.passed else 1


def _cmd_dc(args: argparse.Namespace) -> int:
    import json

    import yaml

    from .dc import check_dc, dc_system_from_dict

    p = Path(args.system)
    text = p.read_text(encoding="utf-8")
    data = json.loads(text) if p.suffix.lower() == ".json" else yaml.safe_load(text)
    if isinstance(data, dict) and data.get("kind") == "naval_scenario":
        data = data.get("dc")
        if data is None:
            raise ModelError("the scenario has no 'dc' section")
    rep = check_dc(dc_system_from_dict(data))
    for f in rep.findings:
        print(f"{f.severity:<22} {f.rule:<16} {f.mode} {f.case:<5} {f.location}: {f.message}")
    print(f"{rep.faults_simulated} faults, {rep.pulse_events} pulse events, "
          f"{len(rep.findings)} findings: {'PASS' if rep.passed else 'FINDINGS'}")
    return 0 if rep.passed else 1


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

    n = sub.add_parser("naval", help="run a naval scenario: generator loss, MIL-STD-1399 "
                       "pulse checks, energy magazine, AC and DC protection")
    n.add_argument("scenario")
    n.add_argument("--out-dir", default="faultline-report", help="report directory")
    n.add_argument("--no-ac", action="store_true", help="skip the AC protection check")
    n.add_argument("--no-dc", action="store_true", help="skip the DC checks")
    n.set_defaults(func=_cmd_naval)

    d = sub.add_parser("dc", help="check a DC zone (a dc file or a naval scenario's dc section)")
    d.add_argument("system")
    d.set_defaults(func=_cmd_dc)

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
