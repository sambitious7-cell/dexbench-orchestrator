"""One execution loop per robot.

Each loop runs its robot's task queue one step at a time:

    PENDING ──send──▶ IN_FLIGHT ──final response──▶ VERIFYING ──outcome──▶ DONE
       ▲                                                 │
       └─────── retry: new cmd_id, next variant ─────────┤
                                                         └──▶ ESCALATED: ticket, robot holds

After the final response the loop evaluates the step's post and pre conditions
from observations taken after that response, classifies the outcome, names the
verdict and picks the action (fleet/orchestrator/verifier.py). A step is DONE only
when its post-condition is observed. When every step is DONE the task's success
condition is checked the same way. Loops never wait on each other: an escalated
robot stops only itself. The operator who works tickets arrives in stage 5.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from fleet.catalog import Catalog, Predicate
from fleet.catalog.predicates import hold_ticks
from fleet.catalog.report import predicate_text
from fleet.protocol import ACCEPTED, Command, Message, Response, seconds
from fleet.site import RobotSite

from .belief import Belief
from .evaluate import Check, check_all, combine
from .log import EventLog
from .planner import StepRun, StepStatus, TaskRun
from .verifier import TASK_ESCALATION, Act, Decision, Outcome, Verdict, classify, decide, judge_task, verdict_for

VERIFY_TICKS = 15  # wait up to 1.5 s (three camera periods) for deciding observations


class Mode(str, Enum):
    IDLE = "IDLE"  # nothing left to do
    AUTO = "AUTO"  # running its queue
    HOLD = "HOLD"  # waiting for the operator


@dataclass
class Context:
    catalog: Catalog
    belief: Belief
    log: EventLog
    tickets: list[dict[str, Any]] = field(default_factory=list)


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
        step.attempts[-1].update(response=response.status, reason=response.reason, responded=seconds(response.tick))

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
            if step.status is StepStatus.VERIFYING and self._verify_step(tick, task, step):
                continue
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
        attempt, variant = len(step.attempts) + 1, step.next_variant()
        cmd_id = f"{self.robot}-{self._next_cmd:04d}"
        self._next_cmd += 1
        step.status, step.cmd_id, step.sent_at = StepStatus.IN_FLIGHT, cmd_id, tick
        step.response = step.received_at = step.deadline = None
        step.attempts.append({"attempt": attempt, "cmd_id": cmd_id, "variant": variant, "sent": seconds(tick)})
        out.append(Command(cmd_id, self.robot, task.run_id, step.index, step.skill.name, step.args, tick, attempt, variant))
        self._event(tick, "CMD", cmd_id=cmd_id, task_run=task.run_id, step=step.index, of=len(task.steps),
                    skill=step.skill.name, action=step.skill.action, args=step.args,
                    attempt=attempt, max_attempts=step.max_attempts, variant=variant)

    def _verify_step(self, tick: int, task: TaskRun, step: StepRun) -> bool:
        """True when the loop can go on in this tick (step done, or a retry to send)."""
        kinds = [k for k in step.skill.evidence if k in self.installed]
        since, sensors = step.response.tick, self.ctx.catalog.sensors
        post = check_all(step.post, self.robot, self.ctx.belief, kinds, since, sensors)
        pre = check_all(step.pre, self.robot, self.ctx.belief, kinds, since, sensors)
        outcome = classify(combine(post), combine(pre), tick >= step.deadline)
        if outcome is None:
            return False
        verdict = verdict_for(step.response.status, outcome)
        decision = decide(outcome, step.skill.rerun, step.max_attempts - len(step.attempts))
        step.attempts[-1].update(verdict=verdict.rule, outcome=outcome.value)
        self._event(tick, "VERDICT", scope="step", task_run=task.run_id, step=step.index, of=len(task.steps),
                    skill=step.skill.name, cmd_id=step.cmd_id, attempt=len(step.attempts),
                    max_attempts=step.max_attempts, response=step.response.status, reason=step.response.reason,
                    rule=verdict.rule, verdict=verdict.name, outcome=outcome.value,
                    evidence=[c.to_dict() for c in post],
                    pre=[c.to_dict() for c in pre] if outcome is not Outcome.DONE else [])

        if decision.act is Act.PROCEED:
            step.status = StepStatus.DONE
            note = "; 로봇은 FAILED를 보고했지만 결과가 관측됨 → 다시 실행하지 않음" if verdict.rule == "V3" else ""
            following = task.current_step()
            if following is None:
                self._action(tick, task, "VERIFY_TASK", decision.rule, "every step confirmed; checking the task's success condition" + note)
            else:
                self._action(tick, task, "NEXT_STEP", decision.rule, f"step {following.index}/{len(task.steps)} {following.skill.name}" + note)
            return True
        if decision.act is Act.RETRY:
            step.status = StepStatus.PENDING
            self._action(tick, task, "RETRY", decision.rule,
                         f"attempt {len(step.attempts) + 1}/{step.max_attempts} variant={step.next_variant()}: {decision.why}")
            return True
        self._escalate(tick, task, step, verdict, outcome, decision, post + pre)
        return False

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
            self._escalate(tick, task, None, verdict, None, TASK_ESCALATION, checks)
            return False
        task.status, task.ended = "DONE", tick
        self.done.append(task)
        self.task = None
        following = f"next {self.queue[0].run_id}" if self.queue else "queue empty"
        self._action(tick, task, "TASK_DONE", verdict.rule, f"{task.run_id} done in {seconds(tick - task.started)} s; {following}")
        return True

    def _escalate(self, tick: int, task: TaskRun, step: StepRun | None, verdict: Verdict, outcome: Outcome | None,
                  decision: Decision, checks: list[Check]) -> None:
        ticket = self._ticket(tick, task, step, verdict, outcome, decision, checks)
        if step is not None:
            step.status = StepStatus.ESCALATED
        task.status = "ESCALATED"
        self.mode = Mode.HOLD
        self._action(tick, task, "ESCALATE", decision.rule, f"{ticket['ticket']} {ticket['priority']}: {decision.why}")
        self._event(tick, "TICKET", **ticket)

    def _ticket(self, tick: int, task: TaskRun, step: StepRun | None, verdict: Verdict, outcome: Outcome | None,
                decision: Decision, checks: list[Check]) -> dict[str, Any]:
        """What the operator gets: the situation, the evidence, what not to do, and when to resume."""
        must_not = []
        if step is not None and step.skill.rerun == "NEVER_BLIND":
            must_not.append(f"{step.skill.name} 자동 재실행 금지: 되돌릴 수 없는 동작 (재실행 정책 NEVER_BLIND)")
        if step is not None and step.skill.rerun == "VERIFY_FIRST":
            must_not.append(f"측정으로 미완료가 확인되기 전 {step.skill.name} 재실행 금지 (재실행 정책 VERIFY_FIRST)")
        must_not.append(f"대상 상태를 확인하기 전 {task.run_id}의 다음 단계 진행 금지")
        if step is None:
            request = "작업 성공 조건을 확인하고 완료 또는 재작업을 표시"
            resume_when = "조작자 완료 표시 + 작업 성공 조건이 관측으로 참 → 다음 작업부터 자율 재개"
        else:
            request = {
                Outcome.CHANGED: "대상의 현재 상태를 확인하고 원격 조작으로 바로잡은 뒤 완료를 표시",
                Outcome.UNCLEAR: "대상을 직접 확인(재측정)하고 기준을 만족하면 완료, 아니면 재작업을 표시",
                Outcome.RETRYABLE: "원격 조작으로 이 단계를 수행하거나 작업 취소를 결정",
            }[outcome]
            after = f"단계 {step.index + 1}부터" if step.index < len(task.steps) else "작업 성공 조건 확인 후 다음 작업부터"
            post_text = ", ".join(predicate_text(p) for p in step.post)
            resume_when = f"조작자 완료 표시 + 단계 {step.index} 작업 후 상태({post_text})가 관측으로 참 → {after} 자율 재개"
        number = len(self.ctx.tickets) + 1
        ticket = {
            "ticket": f"TK-{number:03d}",
            "priority": decision.priority,
            "task_run": task.run_id,
            "instruction": task.instruction,
            "step": step.index if step else None,
            "of": len(task.steps),
            "skill": step.skill.name if step else None,
            "action": step.skill.action if step else None,
            "rerun": step.skill.rerun if step else None,
            "verdict": f"{verdict.rule} {verdict.name}",
            "outcome": outcome.value if outcome else None,
            "why": decision.why,
            "attempts": [dict(a) for a in step.attempts] if step else [],
            "observations": [c.to_dict() for c in checks],
            "must_not": must_not,
            "request": request,
            "resume_when": resume_when,
            "opened": seconds(tick),
        }
        self.ctx.tickets.append({"robot": self.robot, **ticket})
        return ticket

    def _step_in_flight(self) -> StepRun | None:
        if self.task is None:
            return None
        step = self.task.current_step()
        return step if step is not None and step.status is StepStatus.IN_FLIGHT else None

    def _action(self, tick: int, task: TaskRun, action: str, rule: str, detail: str) -> None:
        self._event(tick, "ACTION", task_run=task.run_id, action=action, rule=rule, detail=detail)

    def _event(self, tick: int, kind: str, **fields: object) -> None:
        self.ctx.log.event(tick, self.robot, kind, **fields)


def _verify_ticks(predicates: list[Predicate]) -> int:
    return VERIFY_TICKS + max((hold_ticks(p) for p in predicates), default=0)
