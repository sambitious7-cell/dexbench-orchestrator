"""Scripted faults: how a skill execution turns out differently from normal.

Only the executor reads faults (scenario files, [[faults]]). A fault matches the
nth execution of a skill by a robot, optionally narrowed by a subset of the
command's arguments. When the work phase ends, the fault decides what lands on
the world; when the retract ends, it decides what the robot reports:

    report        SUCCEEDED or FAILED: the robot's response
    robot_reason  the reason the robot puts in its response
    effect        "post" (the normal effect) or "none"
    apply         extra state predicates to make true (partial results)
    set           extra fields to overwrite, {subject: {field: value}}

The orchestrator receives the robot's response and the sensors' observations,
never the fault itself (docs/stage-3.md).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from fleet.catalog import Catalog, Predicate, schema
from fleet.protocol import FAILED, SUCCEEDED, Command
from fleet.site import Site

REPORTS = (SUCCEEDED, FAILED)
EFFECTS = ("post", "none")


class FaultError(Exception):
    pass


@dataclass(frozen=True)
class Fault:
    id: str
    robot: str
    skill: str
    nth: int
    args: dict[str, Any]
    report: str
    robot_reason: str
    effect: str
    apply: tuple[Predicate, ...]
    set: dict[str, dict[str, Any]]

    def matches(self, robot: str, cmd: Command) -> bool:
        return robot == self.robot and cmd.skill == self.skill and all(
            cmd.args.get(key) == value for key, value in self.args.items()
        )

    def summary(self) -> dict[str, Any]:
        return {"fault": self.id, "robot": self.robot, "skill": self.skill, "nth": self.nth,
                "args": self.args, "report": self.report, "effect": self.effect}


def load_faults(entries: list[dict[str, Any]], catalog: Catalog, site: Site) -> list[Fault]:
    faults: list[Fault] = []
    for i, entry in enumerate(entries, 1):
        where = f"faults[{i}]"
        fault = Fault(
            id=str(entry.get("id", "")),
            robot=entry.get("robot", ""),
            skill=entry.get("skill", ""),
            nth=entry.get("nth", 1),
            args=dict(entry.get("args", {})),
            report=entry.get("report", SUCCEEDED),
            robot_reason=str(entry.get("robot_reason", "")),
            effect=entry.get("effect", "post"),
            apply=tuple(entry.get("apply", ())),
            set={subject: dict(fields) for subject, fields in entry.get("set", {}).items()},
        )
        if not fault.id or fault.id in {f.id for f in faults}:
            raise FaultError(f"{where}: id must be present and unique")
        if fault.robot not in site.robots:
            raise FaultError(f"{where} {fault.id}: unknown robot {fault.robot!r}")
        skill = catalog.skills.get(fault.skill)
        if skill is None or skill.kind != "manipulation":
            raise FaultError(f"{where} {fault.id}: {fault.skill!r} is not a manipulation skill")
        unknown_args = sorted(set(fault.args) - set(skill.params))
        if unknown_args:
            raise FaultError(f"{where} {fault.id}: {fault.skill} has no argument(s) {unknown_args}")
        if isinstance(fault.nth, bool) or not isinstance(fault.nth, int) or fault.nth < 1:
            raise FaultError(f"{where} {fault.id}: nth must be a positive integer")
        if fault.report not in REPORTS:
            raise FaultError(f"{where} {fault.id}: report must be one of {list(REPORTS)}")
        if fault.effect not in EFFECTS:
            raise FaultError(f"{where} {fault.id}: effect must be one of {list(EFFECTS)}")
        for pred in fault.apply:
            name = pred.get("pred")
            if name not in schema.PREDICATES or not schema.PREDICATES[name][0] <= set(pred):
                raise FaultError(f"{where} {fault.id}: apply has an invalid predicate {pred!r}")
        faults.append(fault)
    return faults


class FaultPlan:
    """Counts matching executions and hands out the fault for the nth one."""

    def __init__(self, faults: list[Fault]):
        self.faults = list(faults)
        self._count = {fault.id: 0 for fault in self.faults}

    def on_start(self, robot: str, cmd: Command) -> Fault | None:
        """Called when a robot starts executing a command. The first fault in file order wins."""
        fired = None
        for fault in self.faults:
            if fault.matches(robot, cmd):
                self._count[fault.id] += 1
                if fired is None and self._count[fault.id] == fault.nth:
                    fired = fault
        return fired
