"""The assembly point: the only module that imports both the orchestrator and the executor.

It reads a scenario file and splits it. The orchestrator gets the catalog, the
site and the work order. The executor gets the catalog, the site, the scene, the
seed and (from stage 3) the faults. The scenario's name and contents never reach
the orchestrator.

Then it runs virtual time in 0.1 s ticks (docs/architecture.md section 5):
the network delivers, the executor steps, the orchestrator steps, and the
orchestrator's commands go back into the network. After the run, with both logs
closed, the audit scores the orchestrator's claims against the hidden state
(fleet/audit, docs/stage-6.md) and writes audit.json next to the logs.
"""

from __future__ import annotations

import hashlib
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from fleet.audit import AuditReport, audit_run, report_lines, write_report
from fleet.catalog import DEFAULT_ROOT, Catalog, load_catalog
from fleet.jsonlog import JsonlLog
from fleet.orchestrator.core import Orchestrator
from fleet.orchestrator.log import EventLog
from fleet.orchestrator.planner import load_work_order
from fleet.protocol import seconds, ticks
from fleet.sim.executor import Executor, load_scene
from fleet.sim.faults import load_faults
from fleet.sim.operator import load_operator
from fleet.site import load_site

REPO = Path(__file__).resolve().parents[1]
RUNS = REPO / "runs"
SCENARIOS = REPO / "scenarios"
OUTPUTS = ("events.jsonl", "truth.jsonl", "audit.json")


def scenario_paths(folder: Path = SCENARIOS) -> list[Path]:
    """Scenario files: sN_*.toml (the assignment's scenarios) and xN_*.toml (extra checks)."""
    return sorted(p for p in folder.glob("*.toml") if p.stem[:1] in "sx" and p.stem[1:2].isdigit())


class ScenarioError(Exception):
    pass


@dataclass(frozen=True)
class Scenario:
    name: str
    description: str
    path: Path
    site: Path
    work_order: Path
    scene: Path
    seed: int
    max_seconds: float
    faults: tuple[dict, ...] = ()  # executor only
    operator: dict | None = None  # executor only: how the scripted remote operator works tickets


@dataclass
class RunResult:
    scenario: Scenario
    out_dir: Path
    end_tick: int
    finished: bool
    orchestrator: Orchestrator
    hashes: dict[str, str]  # sha256 of events.jsonl, truth.jsonl and audit.json
    audit: AuditReport


def load_scenario(path: Path | str) -> Scenario:
    path = Path(path).resolve()
    try:
        with path.open("rb") as handle:
            body = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ScenarioError(f"{path.name}: {exc}") from exc
    inputs = body.get("inputs", {})
    folder = path.parent
    return Scenario(
        name=body.get("name", path.stem),
        description=body.get("description", ""),
        path=path,
        site=folder / inputs.get("site", "site.toml"),
        work_order=folder / inputs.get("work_order", "work_order.toml"),
        scene=folder / inputs.get("scene", "scene.toml"),
        seed=int(body.get("seed", 1)),
        max_seconds=float(body.get("max_seconds", 300)),
        faults=tuple(body.get("faults", ())),
        operator=body.get("operator"),
    )


def run(
    scenario_path: Path | str,
    out_dir: Path | str | None = None,
    echo: Callable[[str], None] | None = None,
    catalog: Catalog | None = None,
    echo_robots: set[str] | None = None,
) -> RunResult:
    scenario = load_scenario(scenario_path)
    catalog = catalog or load_catalog(DEFAULT_ROOT)
    site = load_site(scenario.site, catalog)
    work_order = load_work_order(scenario.work_order, catalog, site)  # the orchestrator's input
    scene = load_scene(scenario.scene, site)  # the executor's input, with the faults
    faults = load_faults(list(scenario.faults), catalog, site)
    operator = load_operator(scenario.operator, catalog, site)
    out = Path(out_dir) if out_dir is not None else RUNS / scenario.name

    events = EventLog(out / "events.jsonl", echo, echo_robots)
    truth = JsonlLog(out / "truth.jsonl")
    try:
        executor = Executor(catalog, site, scene, scenario.seed, truth, faults, operator)
        orchestrator = Orchestrator(catalog, site, work_order, events)
        tick = 0
        for tick in range(ticks(scenario.max_seconds) + 1):
            to_robots, to_orchestrator = executor.network.deliver(tick)
            executor.step(tick, to_robots)
            for message in orchestrator.step(tick, to_orchestrator):
                executor.network.send_down(tick, message)
            if orchestrator.finished:
                break
        executor.finish(tick)
    finally:
        events.close()
        truth.close()

    report = audit_run(out, scenario.path, catalog)  # after the run: both logs are closed
    write_report(report, out / "audit.json")
    hashes = {name: sha256(out / name) for name in OUTPUTS}
    return RunResult(scenario, out, tick, orchestrator.finished, orchestrator, hashes, report)


def summary(result: RunResult) -> list[str]:
    orch = result.orchestrator
    total = sum(task_count(loop) for loop in orch.loops.values())
    done = sum(len(loop.done) for loop in orch.loops.values())
    lines = [
        "",
        f"{result.scenario.name}: {result.scenario.description}",
        f"{done}/{total} tasks done, ended at t={seconds(result.end_tick)} s (virtual)"
        + ("" if result.finished else f", stopped at the {result.scenario.max_seconds:.0f} s limit"),
    ]
    for robot, loop in orch.loops.items():
        finished = " ".join(f"{run.run_id}({seconds(run.ended)}s)" for run in loop.done) or "-"
        state = loop.mode.value + (f" in {loop.task.run_id}" if loop.mode.value == "HOLD" and loop.task else "")
        lines.append(f"  {robot}  {state:<6} done: {finished}")
    lines += report_lines(result.audit)
    lines.append(f"logs: {result.out_dir}")
    for name, digest in result.hashes.items():
        lines.append(f"  {name:<13} sha256 {digest[:16]}")
    return lines


def task_count(loop) -> int:
    """Every task run the loop was given: done, current, put off (R1) or still queued."""
    return len(loop.done) + (loop.task is not None) + len(loop.deferred) + len(loop.queue)


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()
