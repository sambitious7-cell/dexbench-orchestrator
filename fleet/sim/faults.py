"""Scripted faults: how one command's execution turns out differently from normal.

Only the executor reads faults (scenario files, [[faults]]). A fault binds to the
nth command of a robot that runs a skill (optionally narrowed by a subset of the
command's arguments), counted at its trigger:

    trigger  "received" (default): when the robot starts executing the command
             "sent": when the orchestrator sends it, so a link cut can catch it in transit

What the fault does to that command, any combination of:

    outcome  report (SUCCEEDED or FAILED), robot_reason, effect ("post" or "none"),
             apply (extra predicates to make true), set (fields to overwrite)
    link     { after_s, down_s, path }: the robot's link (or its cell network) drops
             after_s after the trigger and stays down for down_s
    occlude  { subjects, sensors, until }: from the work phase of this execution,
             the listed sensor types lose sight of the subjects until the robot
             starts its next command ("next_command") or for good ("never")

The orchestrator receives only the robot's responses and the sensors' observations,
never the fault itself (docs/stage-3.md, docs/stage-4.md).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from fleet.catalog import Catalog, Predicate, schema
from fleet.protocol import FAILED, SUCCEEDED, Command, ticks
from fleet.site import Site

REPORTS = (SUCCEEDED, FAILED)
EFFECTS = ("post", "none")
TRIGGERS = ("received", "sent")
UNTIL = ("next_command", "never")
PATHS = ("robot", "cell")


class FaultError(Exception):
    pass


@dataclass(frozen=True)
class LinkCut:
    after: int  # ticks from the trigger to the drop
    down: int  # ticks the link stays down
    path: str = "robot"


@dataclass(frozen=True)
class Occlusion:
    subjects: tuple[str, ...]
    sensors: tuple[str, ...]  # sensor types that lose sight of the subjects
    until: str = "next_command"


@dataclass(frozen=True)
class Fault:
    id: str
    robot: str
    skill: str
    nth: int
    args: dict[str, Any]
    trigger: str
    report: str
    robot_reason: str
    effect: str
    apply: tuple[Predicate, ...]
    set: dict[str, dict[str, Any]]
    link: LinkCut | None = None
    occlude: Occlusion | None = None

    def matches(self, robot: str, cmd: Command) -> bool:
        return robot == self.robot and cmd.skill == self.skill and all(
            cmd.args.get(key) == value for key, value in self.args.items()
        )

    @property
    def changes_outcome(self) -> bool:
        return self.report != SUCCEEDED or self.effect != "post" or bool(self.apply) or bool(self.set)

    def summary(self) -> dict[str, Any]:
        record: dict[str, Any] = {"fault": self.id, "robot": self.robot, "skill": self.skill, "nth": self.nth,
                                  "args": self.args, "trigger": self.trigger}
        if self.changes_outcome:
            record.update(report=self.report, effect=self.effect)
        if self.link is not None:
            record["link_cut"] = {"after_s": self.link.after / 10, "down_s": self.link.down / 10, "path": self.link.path}
        if self.occlude is not None:
            record["occlusion"] = {"subjects": list(self.occlude.subjects), "sensors": list(self.occlude.sensors),
                                   "until": self.occlude.until}
        return record


def load_faults(entries: list[dict[str, Any]], catalog: Catalog, site: Site) -> list[Fault]:
    faults: list[Fault] = []
    for i, entry in enumerate(entries, 1):
        where = f"faults[{i}] {entry.get('id', '')}".rstrip()
        fault = Fault(
            id=str(entry.get("id", "")),
            robot=entry.get("robot", ""),
            skill=entry.get("skill", ""),
            nth=entry.get("nth", 1),
            args=dict(entry.get("args", {})),
            trigger=entry.get("trigger", "received"),
            report=entry.get("report", SUCCEEDED),
            robot_reason=str(entry.get("robot_reason", "")),
            effect=entry.get("effect", "post"),
            apply=tuple(entry.get("apply", ())),
            set={subject: dict(fields) for subject, fields in entry.get("set", {}).items()},
            link=_link(entry.get("link"), where),
            occlude=_occlusion(entry.get("occlude"), where),
        )
        if not fault.id or fault.id in {f.id for f in faults}:
            raise FaultError(f"{where}: id must be present and unique")
        if fault.robot not in site.robots:
            raise FaultError(f"{where}: unknown robot {fault.robot!r}")
        skill = catalog.skills.get(fault.skill)
        if skill is None or skill.kind != "manipulation":
            raise FaultError(f"{where}: {fault.skill!r} is not a manipulation skill")
        unknown_args = sorted(set(fault.args) - set(skill.params))
        if unknown_args:
            raise FaultError(f"{where}: {fault.skill} has no argument(s) {unknown_args}")
        if isinstance(fault.nth, bool) or not isinstance(fault.nth, int) or fault.nth < 1:
            raise FaultError(f"{where}: nth must be a positive integer")
        if fault.trigger not in TRIGGERS:
            raise FaultError(f"{where}: trigger must be one of {list(TRIGGERS)}")
        if fault.report not in REPORTS:
            raise FaultError(f"{where}: report must be one of {list(REPORTS)}")
        if fault.effect not in EFFECTS:
            raise FaultError(f"{where}: effect must be one of {list(EFFECTS)}")
        for pred in fault.apply:
            name = pred.get("pred")
            if name not in schema.PREDICATES or not schema.PREDICATES[name][0] <= set(pred):
                raise FaultError(f"{where}: apply has an invalid predicate {pred!r}")
        if fault.occlude is not None:
            missing = sorted(set(fault.occlude.sensors) - set(site.robots[fault.robot].sensors))
            if missing:
                raise FaultError(f"{where}: occlude names sensor type(s) not installed in {fault.robot}'s cell: {missing}")
        if not (fault.changes_outcome or fault.link or fault.occlude):
            raise FaultError(f"{where}: the fault changes nothing")
        faults.append(fault)
    return faults


def _link(spec: dict[str, Any] | None, where: str) -> LinkCut | None:
    if spec is None:
        return None
    after, down, path = spec.get("after_s", 0.1), spec.get("down_s"), spec.get("path", "robot")
    if not _number(after) or after < 0.1:
        raise FaultError(f"{where}: link.after_s must be at least 0.1")
    if not _number(down) or down <= 0:
        raise FaultError(f"{where}: link.down_s must be a positive number")
    if path not in PATHS:
        raise FaultError(f"{where}: link.path must be one of {list(PATHS)}")
    return LinkCut(ticks(after), ticks(down), path)


def _occlusion(spec: dict[str, Any] | None, where: str) -> Occlusion | None:
    if spec is None:
        return None
    subjects, sensors = tuple(spec.get("subjects", ())), tuple(spec.get("sensors", ()))
    until = spec.get("until", "next_command")
    if not subjects or not all(isinstance(s, str) and s for s in subjects):
        raise FaultError(f"{where}: occlude.subjects must be a non-empty list of names")
    if not sensors:
        raise FaultError(f"{where}: occlude.sensors must name at least one sensor type")
    if until not in UNTIL:
        raise FaultError(f"{where}: occlude.until must be one of {list(UNTIL)}")
    return Occlusion(subjects, sensors, until)


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


class FaultPlan:
    """Binds each fault to one command: the nth distinct cmd_id that matches it at its trigger."""

    def __init__(self, faults: list[Fault]):
        self.faults = list(faults)
        self._counted: dict[str, list[str]] = {fault.id: [] for fault in self.faults}
        self._bound: dict[str, Fault] = {}  # cmd_id -> fault; the first fault in file order wins

    def on_sent(self, cmd: Command) -> list[Fault]:
        """Called when the orchestrator sends a command. Returns the faults that bind to it now."""
        return [fault for fault in self.faults if fault.trigger == "sent" and self._binds(fault, cmd.robot, cmd)]

    def on_start(self, robot: str, cmd: Command) -> Fault | None:
        """Called when a robot starts executing a command. Returns the fault bound to it, if any."""
        for fault in self.faults:
            if fault.trigger == "received":
                self._binds(fault, robot, cmd)
        return self._bound.get(cmd.cmd_id)

    def _binds(self, fault: Fault, robot: str, cmd: Command) -> bool:
        counted = self._counted[fault.id]
        if not fault.matches(robot, cmd) or cmd.cmd_id in counted:
            return False
        counted.append(cmd.cmd_id)
        if len(counted) != fault.nth:
            return False
        self._bound.setdefault(cmd.cmd_id, fault)
        return True
