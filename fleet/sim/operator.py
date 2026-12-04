"""The one remote operator, scripted so every scenario replays exactly (docs/stage-5.md).

The operator works one ticket at a time. `respond_s` after the request arrives it
takes control of the robot (the robot accepts no commands while teleoperated; its
heartbeats go on), works for the action's duration, then reaches the goal state it
was asked for: every goal predicate is made true and obstructions in that robot's
cell are cleared. A scripted action can instead give up (UNABLE) or make extra
changes. Reports go to the orchestrator over the station channel.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from fleet.catalog import Catalog, Predicate
from fleet.jsonlog import JsonlLog
from fleet.protocol import DONE, STARTED, UNABLE, Message, OperatorReport, OperatorRequest, seconds, ticks
from fleet.site import Site

from . import effects
from .world import World

DEFAULT_RESPOND_S = 2.0
MIN_TELEOP_S = 8.0


class OperatorScriptError(Exception):
    pass


@dataclass(frozen=True)
class OperatorAction:
    robot: str
    skill: str | None  # None matches any skill (and task-level tickets)
    duration_s: float | None
    report: str
    note: str
    apply: tuple[Predicate, ...] = ()
    set: dict[str, dict[str, Any]] | None = None


@dataclass(frozen=True)
class OperatorScript:
    respond_ticks: int
    actions: tuple[OperatorAction, ...]

    def action_for(self, request: OperatorRequest) -> OperatorAction | None:
        for action in self.actions:
            if action.robot == request.robot and action.skill in (None, request.skill):
                return action
        return None


def load_operator(body: dict[str, Any] | None, catalog: Catalog, site: Site) -> OperatorScript:
    body = body or {}
    respond = body.get("respond_s", DEFAULT_RESPOND_S)
    if not isinstance(respond, (int, float)) or isinstance(respond, bool) or respond < 0.1:
        raise OperatorScriptError("operator.respond_s must be at least 0.1")
    actions = []
    for i, entry in enumerate(body.get("actions", ()), 1):
        where = f"operator.actions[{i}]"
        action = OperatorAction(
            robot=entry.get("robot", ""),
            skill=entry.get("skill"),
            duration_s=entry.get("duration_s"),
            report=entry.get("report", DONE),
            note=str(entry.get("note", "")),
            apply=tuple(entry.get("apply", ())),
            set={subject: dict(fields) for subject, fields in entry.get("set", {}).items()},
        )
        if action.robot not in site.robots:
            raise OperatorScriptError(f"{where}: unknown robot {action.robot!r}")
        if action.skill is not None and action.skill not in catalog.skills:
            raise OperatorScriptError(f"{where}: unknown skill {action.skill!r}")
        if action.report not in (DONE, UNABLE):
            raise OperatorScriptError(f"{where}: report must be {DONE} or {UNABLE}")
        if action.duration_s is not None and (not isinstance(action.duration_s, (int, float)) or action.duration_s < 0.1):
            raise OperatorScriptError(f"{where}: duration_s must be at least 0.1")
        actions.append(action)
    return OperatorScript(ticks(respond), tuple(actions))


@dataclass
class _Job:
    request: OperatorRequest
    action: OperatorAction | None
    start: int
    end: int


class Operator:
    def __init__(self, script: OperatorScript, catalog: Catalog, world: World, robots: dict[str, Any],
                 truth: JsonlLog, clear_view: Callable[[int, str, str], None]):
        self.script = script
        self.catalog = catalog
        self.world = world
        self.robots = robots
        self.truth = truth
        self.clear_view = clear_view  # ends the occlusions in a robot's cell
        self.job: _Job | None = None

    def receive(self, tick: int, request: OperatorRequest, out: list[Message]) -> None:
        self._log(tick, request.robot, "received", ticket=request.ticket, task_run=request.task_run, skill=request.skill)
        if self.job is not None:  # the orchestrator's desk never sends a second ticket; refuse it if it did
            out.append(OperatorReport(request.ticket, request.robot, UNABLE, tick, f"busy with {self.job.request.ticket}"))
            return
        action = self.script.action_for(request)
        if action is not None and action.duration_s is not None:
            duration = ticks(action.duration_s)
        else:
            nominal = self.catalog.skills[request.skill].nominal_s if request.skill else 5.0
            duration = ticks(max(MIN_TELEOP_S, 2 * nominal))
        start = tick + self.script.respond_ticks
        self.job = _Job(request, action, start, start + duration)

    def advance(self, tick: int, out: list[Message]) -> None:
        job = self.job
        if job is None:
            return
        request = job.request
        robot = self.robots[request.robot]
        if tick == job.start:
            robot.teleop = request.ticket
            self._log(tick, request.robot, "teleop_start", ticket=request.ticket)
            out.append(OperatorReport(request.ticket, request.robot, STARTED, tick, "원격 조작 시작"))
        if tick == job.end:
            status, note, changes = self._finish(tick, job)
            robot.teleop = None
            self.job = None
            self._log(tick, request.robot, "teleop_end", ticket=request.ticket, status=status, changes=changes)
            out.append(OperatorReport(request.ticket, request.robot, status, tick, note))

    def _finish(self, tick: int, job: _Job) -> tuple[str, str, list[dict[str, Any]]]:
        request, action = job.request, job.action
        if action is not None and action.report == UNABLE:
            return UNABLE, action.note or "목표 상태를 만들 수 없음", []
        changes: list[dict[str, Any]] = []
        self.clear_view(tick, request.robot, f"operator {request.ticket}")
        try:
            changes += effects.apply([dict(p) for p in request.goal], request.robot, self.world)
            if action is not None and action.apply:
                changes += effects.apply(list(action.apply), request.robot, self.world)
        except effects.EffectError as exc:
            return UNABLE, f"목표 상태를 만들 수 없음: {exc}", changes
        for subject, fields in sorted(((action.set if action else None) or {}).items()):
            for name, value in sorted(fields.items()):
                change = self.world.set(subject, name, value)
                if change is not None:
                    changes.append(change)
        return DONE, (action.note if action and action.note else "원격 조작으로 목표 상태를 만듦"), changes

    def _log(self, tick: int, robot: str, phase: str, **fields: Any) -> None:
        self.truth.write({"t": seconds(tick), "robot": robot, "kind": "OPERATOR", "phase": phase, **fields})
