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

    result = run(args.scenario, args.out, echo=None if args.quiet else print)
    for line in summary(result):
        print(line)
    held = [robot for robot, loop in result.orchestrator.loops.items() if loop.mode.value == "HOLD"]
    return 0 if result.finished and not held else 1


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
    execute.set_defaults(func=cmd_run)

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
