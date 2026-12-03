"""One execution loop per robot.

Each loop runs its robot's task queue one step at a time:

    PENDING ──send──▶ IN_FLIGHT ──final response──▶ VERIFYING ──observations──▶ DONE
                                                         │
                                                         └─ no rule yet (stage 2) ──▶ HELD

A step is DONE only when observations confirm its post-condition; the robot's
"SUCCEEDED" alone is not enough. When every step is DONE the task's success
condition is checked the same way. Loops never wait on each other: a held robot
stops only itself.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from fleet.catalog import Catalog, Predicate
from fleet.catalog.predicates import hold_ticks
from fleet.protocol import ACCEPTED, Command, Message, Response, seconds
from fleet.site import RobotSite

from .belief import Belief
from .evaluate import check_all, combine
from .log import EventLog
from .planner import StepRun, StepStatus, TaskRun
from .verifier import judge_step, judge_task

VERIFY_TICKS = 15  # wait up to 1.5 s (three camera periods) for confirming observations


class Mode(str, Enum):
    IDLE = "IDLE"  # nothing left to do
    AUTO = "AUTO"  # running its queue
    HOLD = "HOLD"  # stopped and waiting for a decision


@dataclass
class Context:
    catalog: Catalog
    belief: Belief
    log: EventLog


class RobotLoop:
    def __init__(self, site: RobotSite, queue: list[TaskRun], ctx: Context):
        self.robot = site.id
        self.installed = site.sensors
        self.queue = list(queue)
        self.ctx = ctx
        self.task: TaskRun | None = None
        self.mode = Mode.AUTO if queue else Mode.IDLE
        self.done: list[TaskRun] = []
        self._next_cmd = 1

    @property
    def finished(self) -> bool:
        return self.mode in (Mode.IDLE, Mode.HOLD)

    # --- messages ---------------------------------------------------------------

    def on_response(self, tick: int, response: Response) -> None:
        step = self._step_in_flight()
        current = step is not None and step.cmd_id == response.cmd_id
        self._event(tick, "RESP", cmd_id=response.cmd_id, status=response.status, reason=response.reason,
                    signals=response.signals, sent=seconds(response.tick), stale=not current)
        if not current or response.status == ACCEPTED:
            return
        step.response = response
        step.received_at = tick
        step.status = StepStatus.VERIFYING
        step.deadline = tick + _verify_ticks(step.post)

    # --- one tick ---------------------------------------------------------------------

    def advance(self, tick: int, out: list[Message]) -> None:
        while self.mode is Mode.AUTO:
            if self.task is None and not self._start_next(tick):
                return
            task = self.task
            step = task.current_step()
            if step is None:
                if not self._verify_task(tick, task):
                    return
                continue
            if step.status is StepStatus.PENDING:
                self._send(tick, task, step, out)
                return
            if step.status is StepStatus.IN_FLIGHT:
                return
            if step.status is StepStatus.VERIFYING and not self._verify_step(tick, task, step):
                return

    # --- the parts ----------------------------------------------------------------------

    def _start_next(self, tick: int) -> bool:
        if not self.queue:
            self.mode = Mode.IDLE
            self._event(tick, "IDLE")
            return False
        task = self.queue.pop(0)
        task.status, task.started = "RUNNING", tick
        self.task = task
        self._event(tick, "TASK", task_run=task.run_id, task=task.task.id, instruction=task.instruction, steps=len(task.steps))
        return True

    def _send(self, tick: int, task: TaskRun, step: StepRun, out: list[Message]) -> None:
        cmd_id = f"{self.robot}-{self._next_cmd:04d}"
        self._next_cmd += 1
        step.status, step.cmd_id, step.sent_at = StepStatus.IN_FLIGHT, cmd_id, tick
        out.append(Command(cmd_id, self.robot, task.run_id, step.index, step.skill.name, step.args, tick))
        self._event(tick, "CMD", cmd_id=cmd_id, task_run=task.run_id, step=step.index, of=len(task.steps),
                    skill=step.skill.name, action=step.skill.action, args=step.args)

    def _verify_step(self, tick: int, task: TaskRun, step: StepRun) -> bool:
        """True when the step is confirmed and the loop can go on."""
        kinds = [k for k in step.skill.evidence if k in self.installed]
        checks = check_all(step.post, self.robot, self.ctx.belief, kinds, step.response.tick, self.ctx.catalog.sensors)
        verdict = judge_step(step.response.status, combine(checks), tick >= step.deadline)
        if verdict is None:
            return False
        self._event(tick, "VERDICT", scope="step", task_run=task.run_id, step=step.index, of=len(task.steps),
                    skill=step.skill.name, cmd_id=step.cmd_id, response=step.response.status,
                    rule=verdict.rule, verdict=verdict.name, evidence=[c.to_dict() for c in checks])
        if not verdict.confirmed:
            step.status = StepStatus.HELD
            self._hold(tick, task, f"{verdict.meaning}: step {step.index} {step.skill.name}, response {step.response.status}")
            return False
        step.status = StepStatus.DONE
        following = task.current_step()
        if following is None:
            self._action(tick, task, "VERIFY_TASK", "every step confirmed; checking the task's success condition")
        else:
            self._action(tick, task, "NEXT_STEP", f"step {following.index}/{len(task.steps)} {following.skill.name}")
        return True

    def _verify_task(self, tick: int, task: TaskRun) -> bool:
        if task.verify_since is None:
            task.status = "VERIFYING"
            task.verify_since = max(step.response.tick for step in task.steps)
            task.verify_deadline = tick + _verify_ticks(task.success)
        checks = check_all(task.success, self.robot, self.ctx.belief, self.installed, task.verify_since, self.ctx.catalog.sensors)
        verdict = judge_task(combine(checks), tick >= task.verify_deadline)
        if verdict is None:
            return False
        self._event(tick, "VERDICT", scope="task", task_run=task.run_id, rule=verdict.rule, verdict=verdict.name,
                    evidence=[c.to_dict() for c in checks])
        if not verdict.confirmed:
            self._hold(tick, task, f"{verdict.meaning}: task success condition")
            return False
        task.status, task.ended = "DONE", tick
        self.done.append(task)
        self.task = None
        following = f"next {self.queue[0].run_id}" if self.queue else "queue empty"
        self._action(tick, task, "TASK_DONE", f"{task.run_id} done in {seconds(tick - task.started)} s; {following}")
        return True

    def _hold(self, tick: int, task: TaskRun, reason: str) -> None:
        self.mode = Mode.HOLD
        task.status = "HELD"
        self._action(tick, task, "HOLD", reason)

    def _step_in_flight(self) -> StepRun | None:
        if self.task is None:
            return None
        step = self.task.current_step()
        return step if step is not None and step.status is StepStatus.IN_FLIGHT else None

    def _action(self, tick: int, task: TaskRun, action: str, detail: str) -> None:
        self._event(tick, "ACTION", task_run=task.run_id, action=action, detail=detail)

    def _event(self, tick: int, kind: str, **fields: object) -> None:
        self.ctx.log.event(tick, self.robot, kind, **fields)


def _verify_ticks(predicates: list[Predicate]) -> int:
    return VERIFY_TICKS + max((hold_ticks(p) for p in predicates), default=0)
