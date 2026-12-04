"""The executor's hidden state over time, rebuilt from truth.jsonl after the run.

World fields come from the INIT snapshot plus every recorded change: robot effects
(EFFECT) and the operator's teleoperation (OPERATOR teleop_end). In a tick the
executor steps before the orchestrator, so a claim the orchestrator made at tick T
is checked against the world after the changes of tick T.
"""

from __future__ import annotations

import copy
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from typing import Any

from fleet.catalog import Predicate
from fleet.catalog.predicates import holds
from fleet.protocol import ticks

NEVER = 10**9  # a tick after the end of every run


def tick(record: dict[str, Any]) -> int:
    return ticks(record["t"])


def holds_in(world: dict[str, dict[str, Any]], pred: Predicate, robot: str) -> bool:
    return holds(pred, robot, lambda ref: world.get(ref.subject, {}).get(ref.field))


class HiddenWorld:
    def __init__(self, truth: list[dict[str, Any]]):
        self.initial = next(r for r in truth if r["kind"] == "INIT")["world"]
        self.final = next((r["world"] for r in reversed(truth) if r["kind"] == "FINAL"), None)
        self.changes: list[tuple[int, dict[str, Any]]] = []
        for record in truth:
            if record["kind"] == "EFFECT" or (record["kind"] == "OPERATOR" and record.get("phase") == "teleop_end"):
                self.changes += [(tick(record), change) for change in record.get("changes", ())]
        self._ticks = [t for t, _ in self.changes]
        self._world = copy.deepcopy(self.initial)
        self._applied = 0

    def _at(self, t: int, before: bool) -> dict[str, dict[str, Any]]:
        """The world after every change at or before tick t (strictly before it if `before`). Read only."""
        n = (bisect_left if before else bisect_right)(self._ticks, t)
        if n < self._applied:
            self._world, self._applied = copy.deepcopy(self.initial), 0
        for _, change in self.changes[self._applied:n]:
            self._world.setdefault(change["subject"], {})[change["field"]] = change["to"]
        self._applied = n
        return self._world

    def value(self, subject: str, field: str, t: int) -> Any:
        return self._at(t, False).get(subject, {}).get(field)

    def has(self, subject: str, field: str, t: int) -> bool:
        return field in self._at(t, False).get(subject, {})

    def holds(self, pred: Predicate, robot: str, t: int, before: bool = False) -> bool:
        return holds_in(self._at(t, before), pred, robot)

    def replayed(self) -> dict[str, dict[str, Any]]:
        return copy.deepcopy(self._at(NEVER, False))


@dataclass(frozen=True)
class Occlusion:
    """Sensor types that could not see some subjects of a robot's cell, from `start` until `end`."""

    robot: str
    subjects: frozenset[str]
    sensors: frozenset[str]
    start: int
    end: int  # first tick the subjects are visible again (NEVER if they never are)

    def hides(self, robot: str, subject: str, kind: str, t: int) -> bool:
        return (robot == self.robot and subject in self.subjects and kind in self.sensors
                and self.start <= t < self.end)


def occlusions(truth: list[dict[str, Any]]) -> list[Occlusion]:
    started: dict[str, dict[str, Any]] = {}
    found: list[Occlusion] = []

    def span(start: dict[str, Any], end: int) -> Occlusion:
        return Occlusion(start["robot"], frozenset(start["subjects"]), frozenset(start["sensors"]), tick(start), end)

    for record in truth:
        if record["kind"] != "OCCLUSION":
            continue
        if record["hidden"]:
            started[record["fault"]] = record
        elif record["fault"] in started:
            found.append(span(started.pop(record["fault"]), tick(record)))
    return found + [span(start, NEVER) for start in started.values()]


class Links:
    """Link state per (path, robot). Every link starts up; a change applies from its tick on,
    before that tick's messages are sent (fleet/sim/network.py)."""

    def __init__(self, truth: list[dict[str, Any]]):
        self._changes: dict[tuple[str, str], list[tuple[int, bool]]] = {}
        for record in truth:
            if record["kind"] == "LINK":
                self._changes.setdefault((record["path"], record["robot"]), []).append((tick(record), record["up"]))

    def up(self, path: str, robot: str, t: int) -> bool:
        state = True
        for when, up in self._changes.get((path, robot), ()):
            if when > t:
                break
            state = up
        return state

    def down_spans(self, path: str, robot: str) -> list[tuple[int, int]]:
        spans: list[tuple[int, int]] = []
        start = None
        for when, up in self._changes.get((path, robot), ()):
            if not up and start is None:
                start = when
            elif up and start is not None:
                spans.append((start, when))
                start = None
        return spans + ([(start, NEVER)] if start is not None else [])
