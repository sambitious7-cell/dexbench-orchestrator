"""Command line: python -m fleet <command>."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from fleet.catalog import DEFAULT_ROOT, CatalogError, load_catalog, validate
from fleet.catalog.report import markdown_table, text_summary


def cmd_validate(args: argparse.Namespace) -> int:
    try:
        catalog = load_catalog(args.catalog)
    except CatalogError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(markdown_table(catalog) if args.markdown else text_summary(catalog))
    issues = validate(catalog)
    if issues:
        print(f"\n{len(issues)} issue(s):")
        for issue in issues:
            print(f"  {issue}")
        return 1
    print("\nOK: the catalog meets the task rules (R2, R3, R4) and the definition format.")
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    from fleet.run import run, summary  # imported here so `validate` works even if a run module is broken

    robots = {r.strip() for r in args.robot.split(",")} if args.robot else None
    result = run(args.scenario, args.out, echo=None if args.quiet else print, echo_robots=robots)
    for line in summary(result):
        print(line)
    return 0 if result.finished else 1  # 1: stopped at the time limit; a ticket is an expected outcome


def cmd_run_all(args: argparse.Namespace) -> int:
    from fleet.run import REPO, run, task_count

    names = sorted(p for p in (REPO / "scenarios").glob("*.toml") if p.stem[:1] in "sx" and p.stem[1:2].isdigit())
    print(f"{'scenario':<28} {'tasks':>5}  {'end s':>6}  {'tickets (robot:ticket priority)':<32} {'link down':<10} events sha256")
    status = 0
    for path in names:
        result = run(path)
        orch = result.orchestrator
        done = sum(len(loop.done) for loop in orch.loops.values())
        total = sum(task_count(loop) for loop in orch.loops.values())
        tickets = ",".join(f"{t['robot']}:{t['ticket']} {t['priority']}" for t in orch.tickets) or "-"
        downs = ",".join(sorted({e["robot"] for e in orch.log.records if e["kind"] == "LINK" and e["state"] == "DOWN"})) or "-"
        end = f"{result.end_tick / 10:.1f}"
        print(f"{path.stem:<28} {done:>2}/{total:<2}  {end:>6}  {tickets:<32} {downs:<10} {result.hashes['events.jsonl'][:16]}")
        status |= 0 if result.finished else 1
    print("logs: runs/<scenario>/events.jsonl (orchestrator), truth.jsonl (executor)")
    return status


def cmd_diff(args: argparse.Namespace) -> int:
    """Where two runs' logs part: the orchestrator's events, then the executor's truth."""
    import json

    from fleet.orchestrator.log import format_event

    for name in ("events.jsonl", "truth.jsonl"):
        a = (args.a / name).read_text(encoding="utf-8").splitlines()
        b = (args.b / name).read_text(encoding="utf-8").splitlines()
        if name == "truth.jsonl":  # line 1 is INIT, which holds each scenario's fault settings
            a, b = a[1:], b[1:]
            print("truth.jsonl (after INIT, which holds the fault settings):")
        same = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
        print(f"{name}: first {same} lines identical ({len(a)} vs {len(b)} lines)")
        for label, lines in (("A", a), ("B", b)):
            if same < len(lines):
                record = json.loads(lines[same])
                text = format_event(record)[0] if name == "events.jsonl" else json.dumps(record, ensure_ascii=False)[:160]
                print(f"  {label}: {text}")
    return 0


def main(argv: list[str] | None = None) -> int:
    _use_utf8_output()
    parser = argparse.ArgumentParser(prog="python -m fleet", description="DexBench four-domain orchestrator")
    commands = parser.add_subparsers(dest="command", required=True)

    check = commands.add_parser("validate", help="check the task catalog against the assignment rules")
    check.add_argument("--catalog", type=Path, default=DEFAULT_ROOT, help="catalog directory (default: ./catalog)")
    check.add_argument("--markdown", action="store_true", help="print the task list as a Markdown table")
    check.set_defaults(func=cmd_validate)

    execute = commands.add_parser("run", help="run one scenario and write runs/<name>/events.jsonl and truth.jsonl")
    execute.add_argument("scenario", type=Path, help="scenario file, e.g. scenarios/s1_normal.toml")
    execute.add_argument("--out", type=Path, default=None, help="output directory (default: runs/<scenario name>)")
    execute.add_argument("--quiet", action="store_true", help="print only the summary")
    execute.add_argument("--robot", default=None, help="print only these robots' events, e.g. MF or LG,MF (the log file keeps all)")
    execute.set_defaults(func=cmd_run)

    every = commands.add_parser("run-all", help="run every scenario and print one summary line each")
    every.set_defaults(func=cmd_run_all)

    compare = commands.add_parser("diff", help="show where two runs' logs part, e.g. the S4c/S4d pair")
    compare.add_argument("a", type=Path, help="run directory, e.g. runs/s4c_fasten_done")
    compare.add_argument("b", type=Path, help="run directory, e.g. runs/s4d_fasten_not_done")
    compare.set_defaults(func=cmd_diff)

    args = parser.parse_args(argv)
    return args.func(args)


def _use_utf8_output() -> None:
    """Task instructions are Korean; keep them readable when output is redirected."""
    for stream in (sys.stdout, sys.stderr):
        encoding = (getattr(stream, "encoding", "") or "").lower().replace("-", "")
        if encoding != "utf8" and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


if __name__ == "__main__":
    sys.exit(main())
