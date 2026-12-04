"""Runs each scenario once per test process and shares the result between test modules."""

import functools
import json
import tempfile
from pathlib import Path

from fleet.run import run

SCENARIOS = Path(__file__).resolve().parents[1] / "scenarios"
ALL = sorted(path.stem for path in SCENARIOS.glob("*.toml") if path.stem[:1] in "sx" and path.stem[1:2].isdigit())
_TMP = tempfile.TemporaryDirectory()


@functools.lru_cache(maxsize=None)
def result(name):
    return run(SCENARIOS / f"{name}.toml", Path(_TMP.name) / name)


def events(name):
    return result(name).orchestrator.log.records


def event_lines(name):
    return (result(name).out_dir / "events.jsonl").read_text(encoding="utf-8").splitlines()


def truth(name):
    text = (result(name).out_dir / "truth.jsonl").read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines()]


def of(name, kind, robot=None, **fields):
    return [e for e in events(name) if e["kind"] == kind and (robot is None or e["robot"] == robot)
            and all(e.get(k) == v for k, v in fields.items())]


def actions(name, robot, action=None):
    return [e for e in of(name, "ACTION", robot) if action is None or e["action"] == action]
