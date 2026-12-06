"""Command line: python -m fleet <command>."""

from __future__ import annotations

import argparse
import sys
import tomllib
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
    # 1: stopped at the time limit, or the audit found a wrong claim; a ticket is an expected outcome
    return 0 if result.finished and result.audit.passed and result.audit.expected is not False else 1


def cmd_audit(args: argparse.Namespace) -> int:
    from fleet.audit import audit_run, report_lines, write_report
    from fleet.run import SCENARIOS

    scenario = args.scenario or SCENARIOS / f"{args.run.name}.toml"
    report = audit_run(args.run, scenario)
    write_report(report, args.run / "audit.json")
    for line in report_lines(report, everything=args.all):
        print(line)
    return 0 if report.passed and report.expected is not False else 1


def cmd_run_all(args: argparse.Namespace) -> int:
    from fleet.audit import ABSTAINED, ERROR, report_lines
    from fleet.repro import RECORD, child_hash_seed, matches_record, read_record, rerun_in_child, write_record
    from fleet.run import REPO, RUNS, run, scenario_paths, task_count

    out = args.out or RUNS
    results = {path.stem: run(path, out / path.stem) for path in scenario_paths()}
    child = None if args.once else rerun_in_child(list(results))
    record = None if args.once or args.record else read_record()
    print(f"{'scenario':<28} {'tasks':>5}  {'end s':>6}  {'tickets':<12} {'link down':<9}  "
          f"{'audit':<5} {'judged':>7} {'unknown':>7}  {'expect':<6} {'rerun':<5} record")
    good = True
    for stem, result in results.items():
        orch, report = result.orchestrator, result.audit
        done = sum(len(loop.done) for loop in orch.loops.values())
        total = sum(task_count(loop) for loop in orch.loops.values())
        tickets = ",".join(f"{t['robot']} {t['priority']}" for t in orch.tickets) or "-"
        downs = ",".join(sorted({e["robot"] for e in orch.log.records if e["kind"] == "LINK" and e["state"] == "DOWN"})) or "-"
        judged = report.of("verdict") + report.of("task")
        right = f"{sum(f.result != ERROR for f in judged)}/{len(judged)}"
        unknown = sum(f.result == ABSTAINED for f in judged) or "-"
        expect = {True: "ok", False: "FAIL", None: "-"}[report.expected]
        rerun = "-" if child is None else child.status(stem, result.hashes)
        recorded = "-" if record is None else ("same" if matches_record(record, stem, result.hashes) else "DIFF")
        print(f"{stem:<28} {done:>2}/{total:<2}  {result.end_tick / 10:>6.1f}  {tickets:<12} {downs:<9}  "
              f"{'PASS' if report.passed else 'FAIL':<5} {right:>7} {unknown:>7}  {expect:<6} {rerun:<5} {recorded}")
        good &= (result.finished and report.passed and report.expected is not False
                 and rerun in ("-", "same") and recorded in ("-", "same"))
    where = out.relative_to(REPO).as_posix() if out.is_relative_to(REPO) else out.as_posix()
    print(f"\nlogs: {where}/<scenario>/events.jsonl, truth.jsonl, audit.json")
    print("judged: verdicts the audit found right (a justified unknown counts as right) / all step and task verdicts")
    if not args.once:
        print(f"rerun: every scenario again in a child process (PYTHONHASHSEED={child_hash_seed()}), SHA-256 compared")
        if not child.ok:
            print(f"rerun: the child process exited with {child.returncode} or did not write every output (FAIL):\n"
                  + child.errors)
        print(f"record: {RECORD.relative_to(RECORD.parents[1]).as_posix()}" + ("" if record else " (not compared)"))
    for stem, result in results.items():
        if not (result.audit.passed and result.audit.expected is not False):
            print(f"\n{stem}:")
            for line in report_lines(result.audit):
                print(line)
    if args.record:
        if not good or args.once:
            print("not recorded: every scenario must finish, pass its audit and expectations, and rerun the same"
                  " in a second process (so --record cannot be combined with --once)")
            return 1
        write_record({stem: result.hashes for stem, result in results.items()})
        print(f"recorded {sum(len(r.hashes) for r in results.values())} hashes in {RECORD.name}")
    return 0 if good else 1


def cmd_console(args: argparse.Namespace) -> int:
    from fleet.console.data import RUNS, RunStore

    if args.export is not None:
        from fleet.console.export import export_html

        folder = args.export.resolve()
        path = export_html(RunStore(folder.parent), folder.name, args.output)
        print(f"wrote {path}  (opens without a server; no command buttons)")
        return 0
    from fleet.console.server import serve

    return serve(RunStore(args.runs or RUNS), args.port, args.open)


def cmd_usd(args: argparse.Namespace) -> int:
    from fleet.replay.usd import ReplayError, write_replay

    if args.dexbench is not None:
        from fleet.replay.dexbench import write_dexbench

        try:
            data, rooms, view, replay = write_dexbench(args.run, args.start, args.end, args.dexbench)
        except (ReplayError, FileNotFoundError, tomllib.TOMLDecodeError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        print(f"wrote {data}  (the replay in DexBench rooms, 1 time code = 1 tick = 0.1 s)")
        print(f"wrote {rooms}  (the four rooms, referenced from {args.dexbench}; walls and ceilings hidden)")
        print(f"wrote {view}  (open this one in Isaac Sim: /World/Camera shows all four rooms;"
              " /World/CloseMF and /World/CloseHT are close-ups)")
        return 0
    try:
        data, view, replay = write_replay(args.run, args.start, args.end)
    except (ReplayError, FileNotFoundError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(f"wrote {data}  (whole run 0.0 to {replay.end / 10:.1f} s, 1 time code = 1 tick = 0.1 s)")
    print(f"wrote {view}  (open this one in Isaac Sim: 30 time codes per second)")
    print("Movie Capture: camera /World/Camera, fps 30, range in seconds over the same window,"
          " RTX - Interactive (Path Tracing) 16 spp; or tools/isaac_render.py (docs/stage-8.md)")
    return 0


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

    every = commands.add_parser("run-all", help="run and audit every scenario, rerun them in a second process, "
                                                "compare with scenarios/expected.sha256")
    every.add_argument("--once", action="store_true", help="run once: no second process, no comparison with the record")
    every.add_argument("--record", action="store_true", help="write scenarios/expected.sha256 from this run")
    every.add_argument("--out", type=Path, default=None, help="output directory (default: ./runs)")
    every.set_defaults(func=cmd_run_all)

    console = commands.add_parser("console", help="read-only web console on http://127.0.0.1:8765/, or --export one run")
    console.add_argument("--port", type=int, default=8765, help="port on 127.0.0.1 (default: 8765)")
    console.add_argument("--open", action="store_true", help="open the console in the default browser")
    console.add_argument("--runs", type=Path, default=None, help="run directories to show (default: ./runs)")
    console.add_argument("--export", type=Path, default=None, metavar="RUN_DIR",
                         help="write RUN_DIR/console.html, one self-contained file, instead of serving")
    console.add_argument("--output", type=Path, default=None, help="with --export: where to write the file")
    console.set_defaults(func=cmd_console)

    usd = commands.add_parser("usd", help="write the executor's ground truth of a run as a USD scene for Isaac Sim")
    usd.add_argument("run", type=Path, help="run directory, e.g. runs/s5_concurrent")
    usd.add_argument("--start", type=float, default=None, help="window start in seconds (default: 0)")
    usd.add_argument("--end", type=float, default=None, help="window end in seconds (default: the end of the run)")
    usd.add_argument("--dexbench", type=Path, default=None,
                     help="the DexBench assets folder (<dexbench>/assets): draw the replay inside DexBench's four rooms"
                          " in runs/<run>/dexbench/ (tools/dexbench_assets.py downloads them)")
    usd.set_defaults(func=cmd_usd)

    rescore = commands.add_parser("audit", help="audit a finished run again: its claims against the hidden state")
    rescore.add_argument("run", type=Path, help="run directory, e.g. runs/x1_torque_at_boundary")
    rescore.add_argument("--scenario", type=Path, default=None, help="scenario file (default: scenarios/<run dir name>.toml)")
    rescore.add_argument("--all", action="store_true", help="list every finding, not only unknowns and errors")
    rescore.set_defaults(func=cmd_audit)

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
