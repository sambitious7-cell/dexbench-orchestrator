"""A simulated humanoid: runs one skill at a time and keeps a journal of commands.

A skill runs in three phases: approach (30%), work (40%), retract (30%) of its
nominal duration. The skill's effect lands on the world when the work phase ends;
the robot reports SUCCEEDED when the retract ends.

Before starting, the robot checks the skill's pre-condition against the hidden
world, as a real robot would fail to pick with a full hand. The journal records
every cmd_id the robot received and how it ended. A cmd_id that arrives again is
not run again: the robot replays the stored response (at-most-once execution).

If its link drops, the robot finishes the skill it is running and then stands
still: nothing new can reach it, and what it sends is lost until the link is back
(docs/stage-4.md). It answers a JournalQuery from the journal with the processing
state and the stored final response, never with the world changes.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from fleet.catalog import Catalog, Skill
from fleet.jsonlog import JsonlLog
from fleet.protocol import (ACCEPTED, FAILED, NOT_RECEIVED, RUNNING, SUCCEEDED, Command, Heartbeat, JournalEntry,
                            JournalQuery, Message, Response, seconds, ticks)

from . import effects
from .faults import Fault, FaultPlan
from .world import World

APPROACH, WORK, RETRACT = "approach", "work", "retract"


@dataclass
class Active:
    cmd: Command
    skill: Skill
    work_at: int  # first tick of the work phase
    effect_at: int  # the work phase ends and the effect lands
    end_at: int  # the retract ends and the robot reports
    fault: Fault | None = None  # a scripted fault bound to this command


@dataclass
class JournalRecord:
    """The robot's own record of one command. `changes` is ground truth for
    truth.jsonl and never leaves the executor."""

    cmd_id: str
    skill: str
    status: str  # RUNNING, SUCCEEDED or FAILED
    started: int
    ended: int | None = None
    reason: str = ""
    final: Response | None = None  # the final response, once sent
    changes: list[dict[str, Any]] = field(default_factory=list)


def phase_ticks(skill: Skill) -> tuple[int, int, int]:
    total = max(3, ticks(skill.nominal_s))
    approach = total * 3 // 10
    work = total * 4 // 10
    return approach, work, total - approach - work


StartHook = Callable[[int, "Robot", Active], None]


class Robot:
    def __init__(self, robot_id: str, catalog: Catalog, world: World, truth: JsonlLog,
                 faults: FaultPlan | None = None, on_start: StartHook | None = None):
        self.id = robot_id
        self.catalog = catalog
        self.world = world
        self.truth = truth
        self.faults = faults or FaultPlan([])
        self.on_start = on_start  # the executor schedules link cuts and occlusions here
        self.active: Active | None = None
        self.journal: dict[str, JournalRecord] = {}
        self.heartbeat_seq = 0
        self.teleop: str | None = None  # the ticket the remote operator is working on this robot

    # --- messages in --------------------------------------------------------------

    def receive(self, tick: int, cmd: Command, out: list[Message]) -> None:
        record = self.journal.get(cmd.cmd_id)
        if record is not None:
            self._log(tick, "DUPLICATE", cmd_id=cmd.cmd_id, status=record.status)
            stored = record.final
            if stored is None:  # still running: confirm it started, do not start it again
                out.append(Response(cmd.cmd_id, self.id, ACCEPTED, tick, "", {"replayed": True}))
            else:
                out.append(Response(cmd.cmd_id, self.id, stored.status, tick, stored.reason, {**stored.signals, "replayed": True}))
            return

        skill = self.catalog.skills.get(cmd.skill)
        record = JournalRecord(cmd.cmd_id, cmd.skill, RUNNING, started=tick)
        self.journal[cmd.cmd_id] = record
        reason = ""
        if skill is None:
            reason = f"unknown skill {cmd.skill}"
        elif self.teleop is not None:
            reason = f"under teleoperation ({self.teleop})"
        elif self.active is not None:
            reason = f"busy with {self.active.cmd.cmd_id}"
        else:
            failed_pre = effects.unmet(effects.bind(skill.pre, cmd.args), self.id, self.world)
            if failed_pre:
                reason = "precondition not met: " + ", ".join(p["pred"] for p in failed_pre)
        self._log(tick, "CMD_RECEIVED", cmd_id=cmd.cmd_id, skill=cmd.skill, args=cmd.args, attempt=cmd.attempt,
                  variant=cmd.variant, purpose=cmd.purpose, accepted=not reason, reason=reason)
        if reason:
            self._finish(tick, record, FAILED, reason, out)
            return

        approach, work, retract = phase_ticks(skill)
        fault = self.faults.on_start(self.id, cmd)
        self.active = Active(cmd, skill, tick + approach, tick + approach + work, tick + approach + work + retract, fault)
        if self.on_start is not None:
            self.on_start(tick, self, self.active)
        out.append(Response(cmd.cmd_id, self.id, ACCEPTED, tick, "", self._signals()))

    def report(self, tick: int, query: JournalQuery, out: list[Message]) -> None:
        """Answer a JournalQuery from the robot's own record of the command."""
        record = self.journal.get(query.cmd_id)
        status, final = (NOT_RECEIVED, None) if record is None else (record.status, record.final)
        self._log(tick, "JOURNAL_QUERY", cmd_id=query.cmd_id, status=status)
        out.append(JournalEntry(query.cmd_id, self.id, status, tick, final))

    # --- time passes ----------------------------------------------------------

    def advance(self, tick: int, out: list[Message]) -> None:
        active = self.active
        if active is None:
            return
        record = self.journal[active.cmd.cmd_id]
        if tick == active.work_at:
            self._log(tick, "PHASE", cmd_id=active.cmd.cmd_id, phase=WORK)
        if tick == active.effect_at:
            record.changes = self._effect(tick, active)
            self._log(tick, "EFFECT", cmd_id=active.cmd.cmd_id, changes=record.changes)
            self._log(tick, "PHASE", cmd_id=active.cmd.cmd_id, phase=RETRACT)
        if tick == active.end_at:
            self.active = None
            fault = active.fault
            if fault is None or not fault.changes_outcome:
                self._finish(tick, record, SUCCEEDED, "", out)
            else:
                self._finish(tick, record, fault.report, fault.robot_reason, out)

    def heartbeat(self, tick: int, out: list[Message]) -> None:
        self.heartbeat_seq += 1
        out.append(Heartbeat(self.id, self.heartbeat_seq, tick))

    # --- helpers ------------------------------------------------------------------

    def _effect(self, tick: int, active: Active) -> list[dict[str, Any]]:
        fault = active.fault
        if fault is None or not fault.changes_outcome:
            return effects.apply(effects.bind(active.skill.post, active.cmd.args), self.id, self.world)
        changes: list[dict[str, Any]] = []
        if fault.effect == "post":
            changes += effects.apply(effects.bind(active.skill.post, active.cmd.args), self.id, self.world)
        if fault.apply:
            changes += effects.apply(list(fault.apply), self.id, self.world)
        for subject, fields in sorted(fault.set.items()):
            for name, value in sorted(fields.items()):
                change = self.world.set(subject, name, value)
                if change is not None:
                    changes.append(change)
        self._log(tick, "FAULT", cmd_id=active.cmd.cmd_id, **fault.summary())
        return changes

    def _finish(self, tick: int, record: JournalRecord, status: str, reason: str, out: list[Message]) -> None:
        record.status, record.ended, record.reason = status, tick, reason
        record.final = Response(record.cmd_id, self.id, status, tick, reason, self._signals())
        self._log(tick, "CMD_DONE", cmd_id=record.cmd_id, status=status, reason=reason)
        out.append(record.final)

    def _signals(self) -> dict[str, Any]:
        """What the robot knows from its own sensors: here, whether the gripper is closed on something."""
        return {"gripper": "closed" if self.world.get(self.id, "holding") is not None else "open"}

    def _log(self, tick: int, kind: str, **fields: Any) -> None:
        self.truth.write({"t": seconds(tick), "robot": self.id, "kind": kind, **fields})
