"""A simulated humanoid: runs one skill at a time and keeps a journal of commands.

A skill runs in three phases: approach (30%), work (40%), retract (30%) of its
nominal duration. The skill's effect lands on the world when the work phase ends;
the robot reports SUCCEEDED when the retract ends.

Before starting, the robot checks the skill's pre-condition against the hidden
world, as a real robot would fail to pick with a full hand. The journal records
the result of every cmd_id, and a cmd_id that arrives again is not run again:
the robot replays the stored response instead (at-most-once execution).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from fleet.catalog import Catalog, Skill
from fleet.jsonlog import JsonlLog
from fleet.protocol import ACCEPTED, FAILED, SUCCEEDED, Command, Heartbeat, Message, Response, seconds, ticks

from . import effects
from .faults import Fault, FaultPlan
from .world import World

APPROACH, WORK, RETRACT = "approach", "work", "retract"
RUNNING = "RUNNING"


@dataclass
class Active:
    cmd: Command
    skill: Skill
    work_at: int  # first tick of the work phase
    effect_at: int  # the work phase ends and the effect lands
    end_at: int  # the retract ends and the robot reports
    fault: Fault | None = None  # a scripted fault for this execution


@dataclass
class JournalEntry:
    cmd_id: str
    skill: str
    status: str  # RUNNING, SUCCEEDED or FAILED
    started: int
    ended: int | None = None
    reason: str = ""
    last_response: Response | None = None
    changes: list[dict[str, Any]] = field(default_factory=list)


def phase_ticks(skill: Skill) -> tuple[int, int, int]:
    total = max(3, ticks(skill.nominal_s))
    approach = total * 3 // 10
    work = total * 4 // 10
    return approach, work, total - approach - work


class Robot:
    def __init__(self, robot_id: str, catalog: Catalog, world: World, truth: JsonlLog, faults: FaultPlan | None = None):
        self.id = robot_id
        self.catalog = catalog
        self.world = world
        self.truth = truth
        self.faults = faults or FaultPlan([])
        self.active: Active | None = None
        self.journal: dict[str, JournalEntry] = {}
        self.heartbeat_seq = 0

    # --- messages in --------------------------------------------------------------

    def receive(self, tick: int, cmd: Command, out: list[Message]) -> None:
        entry = self.journal.get(cmd.cmd_id)
        if entry is not None:
            self._log(tick, "DUPLICATE", cmd_id=cmd.cmd_id, status=entry.status)
            if entry.last_response is not None:
                self._respond(tick, entry, entry.last_response.status, entry.reason, {"replayed": True}, out)
            return

        skill = self.catalog.skills.get(cmd.skill)
        entry = JournalEntry(cmd.cmd_id, cmd.skill, RUNNING, started=tick)
        self.journal[cmd.cmd_id] = entry
        reason = ""
        if skill is None:
            reason = f"unknown skill {cmd.skill}"
        elif self.active is not None:
            reason = f"busy with {self.active.cmd.cmd_id}"
        else:
            failed_pre = effects.unmet(effects.bind(skill.pre, cmd.args), self.id, self.world)
            if failed_pre:
                reason = "precondition not met: " + ", ".join(p["pred"] for p in failed_pre)
        self._log(tick, "CMD_RECEIVED", cmd_id=cmd.cmd_id, skill=cmd.skill, args=cmd.args, attempt=cmd.attempt,
                  variant=cmd.variant, accepted=not reason, reason=reason)
        if reason:
            self._finish(tick, entry, FAILED, reason, out)
            return

        approach, work, retract = phase_ticks(skill)
        fault = self.faults.on_start(self.id, cmd)
        self.active = Active(cmd, skill, tick + approach, tick + approach + work, tick + approach + work + retract, fault)
        self._respond(tick, entry, ACCEPTED, "", {}, out)

    # --- time passes ----------------------------------------------------------

    def advance(self, tick: int, out: list[Message]) -> None:
        active = self.active
        if active is None:
            return
        entry = self.journal[active.cmd.cmd_id]
        if tick == active.work_at:
            self._log(tick, "PHASE", cmd_id=active.cmd.cmd_id, phase=WORK)
        if tick == active.effect_at:
            fault = active.fault
            changes: list[dict[str, Any]] = []
            if fault is None or fault.effect == "post":
                changes += effects.apply(effects.bind(active.skill.post, active.cmd.args), self.id, self.world)
            if fault is not None:
                if fault.apply:
                    changes += effects.apply(list(fault.apply), self.id, self.world)
                for subject, fields in sorted(fault.set.items()):
                    for name, value in sorted(fields.items()):
                        change = self.world.set(subject, name, value)
                        if change is not None:
                            changes.append(change)
                self._log(tick, "FAULT", cmd_id=active.cmd.cmd_id, **fault.summary())
            entry.changes = changes
            self._log(tick, "EFFECT", cmd_id=active.cmd.cmd_id, changes=changes)
            self._log(tick, "PHASE", cmd_id=active.cmd.cmd_id, phase=RETRACT)
        if tick == active.end_at:
            self.active = None
            if active.fault is None:
                self._finish(tick, entry, SUCCEEDED, "", out)
            else:
                self._finish(tick, entry, active.fault.report, active.fault.robot_reason, out)

    def heartbeat(self, tick: int, out: list[Message]) -> None:
        self.heartbeat_seq += 1
        out.append(Heartbeat(self.id, self.heartbeat_seq, tick))

    # --- helpers ------------------------------------------------------------------

    def _finish(self, tick: int, entry: JournalEntry, status: str, reason: str, out: list[Message]) -> None:
        entry.status = status
        entry.ended = tick
        entry.reason = reason
        self._log(tick, "CMD_DONE", cmd_id=entry.cmd_id, status=status, reason=reason)
        self._respond(tick, entry, status, reason, {}, out)

    def _respond(self, tick: int, entry: JournalEntry, status: str, reason: str, extra: dict[str, Any], out: list[Message]) -> None:
        signals = {"gripper": "closed" if self.world.get(self.id, "holding") is not None else "open", **extra}
        response = Response(entry.cmd_id, self.id, status, tick, reason, signals)
        if not extra:
            entry.last_response = response
        out.append(response)

    def _log(self, tick: int, kind: str, **fields: Any) -> None:
        self.truth.write({"t": seconds(tick), "robot": self.id, "kind": kind, **fields})
