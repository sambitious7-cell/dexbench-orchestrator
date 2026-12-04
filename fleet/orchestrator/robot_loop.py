"""One execution loop per robot.

Each loop runs its robot's task queue one step at a time:

    PENDING ──send──▶ IN_FLIGHT ──final response──▶ VERIFYING ──outcome──▶ DONE
       ▲                                              │   ▲
       └──── retry: new cmd_id · resend: same ────────┤   └── clear view (CLEARING)
                                                      └──▶ ESCALATED: ticket, robot holds

After the final response the loop evaluates the step's post and pre conditions
from observations taken after that response, classifies the outcome, names the
verdict and picks the action (verifier.py). A step is DONE only when its
post-condition is observed. If the target is hidden, the loop first sends the
skill's clear-view motion once and judges from observations taken after it.

When the link drops (link.py) the loop holds: it sends nothing and its deadlines
stop. When the link is back it reconciles (recovery.py): a journal query for the
command whose final response it never got, the normal tables on fresh
observations, and, before the first task command after the outage, a resume
check of that step's start condition. Loops never wait on each other.
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from fleet.catalog import Catalog, Predicate
from fleet.catalog.predicates import hold_ticks
from fleet.catalog.report import predicate_text
from fleet.protocol import (ACCEPTED, CLEAR_VIEW, STEP, SUCCEEDED, Command, JournalEntry, JournalQuery, Message,
                            Response, seconds, ticks)
from fleet.site import RobotSite

from .belief import Belief
from .evaluate import Check, Truth, check_all, combine
from .log import EventLog
from .planner import StepRun, StepStatus, TaskRun
from .recovery import journal_rule, resume_decision, resume_point
from .verifier import TASK_ESCALATION, Act, Decision, Outcome, Verdict, classify, decide, judge_task, verdict_for

VERIFY_TICKS = 15  # wait up to 1.5 s (three camera periods) for deciding observations
REQUERY_MARGIN = 10  # ask about a RUNNING command again 1 s after its expected end


class Mode(str, Enum):
    IDLE = "IDLE"  # nothing left to do
    AUTO = "AUTO"  # running its queue, reconciliation included
    LINK_HOLD = "LINK_HOLD"  # link down: sends nothing, deadlines stopped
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
        self.outstanding: Command | None = None  # sent; its final response not yet received
        self.resend: Command | None = None  # J1: goes out again with the same cmd_id
        self.query: str | None = None  # cmd_id of a JournalQuery waiting for its entry
        self.query_due = False
        self.requery_at: int | None = None
        self.fresh_since = 0  # cell clock: evidence must be sampled at or after the latest recovery point
        self.gate_since: int | None = None  # after an outage: the next task command needs a resume check
        self.gate_deadline: int | None = None

    @property
    def finished(self) -> bool:
        return self.mode in (Mode.IDLE, Mode.HOLD)

    # --- messages ---------------------------------------------------------------

    def on_response(self, tick: int, response: Response) -> None:
        cmd = self.outstanding
        current = cmd is not None and cmd.cmd_id == response.cmd_id
        self._event(tick, "RESP", cmd_id=response.cmd_id, status=response.status, reason=response.reason,
                    signals=response.signals, sent=seconds(response.tick), stale=not current)
        if current and response.status != ACCEPTED:
            self._final(tick, cmd, response, response.tick)

    def on_journal(self, tick: int, entry: JournalEntry) -> None:
        current = entry.cmd_id == self.query
        stored = entry.response
        self._event(tick, "JOURNAL", cmd_id=entry.cmd_id, status=entry.status, sent=seconds(entry.tick),
                    response=None if stored is None else {"status": stored.status, "reason": stored.reason,
                                                          "signals": stored.signals, "sent": seconds(stored.tick)},
                    stale=not current)
        if not current:
            return
        self.query = None
        cmd = self.outstanding
        if cmd is None or cmd.cmd_id != entry.cmd_id:
            return  # its final response arrived while the query was out
        rule = journal_rule(entry.status)
        if rule.rule == "J1" and cmd.purpose == CLEAR_VIEW:
            # A recovery motion has no start condition (the validator enforces it for utility skills)
            # and does not change the target, so it is resent at once. The step keeps its stored
            # response and stays CLEARING; the task step's resume check (A8) does not apply.
            self.resend, self.outstanding = cmd, None
            self._action(tick, self.task, "RESEND", "J1",
                         f"{cmd.cmd_id} {cmd.skill}: 로봇이 받지 못한 시야 확보 명령 → 시작 조건이 없고 대상 상태를 "
                         f"바꾸지 않는 복구 명령이라, 작업 단계의 재개 확인 없이 같은 cmd_id로 다시 보냄")
        elif rule.rule == "J1":
            self.resend, self.outstanding = cmd, None
            self.task.current_step().status = StepStatus.PENDING
            self._action(tick, self.task, "RESEND", "J1", f"{cmd.cmd_id}: {rule.why}")
        elif rule.rule == "J2":
            expected_end = cmd.tick + ticks(self.ctx.catalog.skills[cmd.skill].nominal_s)
            self.requery_at = max(tick, expected_end) + REQUERY_MARGIN
            self._action(tick, self.task, "WAIT", "J2", f"{cmd.cmd_id}: {rule.why}; 오지 않으면 {seconds(self.requery_at)}초에 다시 조회")
        else:
            self._action(tick, self.task, "USE_STORED", "J3", f"{cmd.cmd_id} {stored.status}: {rule.why}")
            self._final(tick, cmd, stored, max(stored.tick, self.fresh_since))

    def on_link_down(self, tick: int) -> None:
        if self.mode is not Mode.AUTO:
            return  # idle, or already waiting for the operator
        self.mode = Mode.LINK_HOLD
        self.query, self.query_due, self.requery_at = None, False, None
        self._action(tick, self.task, "HOLD", "L1", f"링크 DOWN → 새 명령·조회를 보내지 않고 판정 마감을 멈춤. {self._situation()}")

    def on_link_up(self, tick: int, sent: int) -> None:
        """The link is back; `sent` is when the robot made the heartbeat that showed it (cell clock)."""
        self.fresh_since = max(self.fresh_since, sent)
        if self.mode is not Mode.LINK_HOLD:
            return
        self.mode = Mode.AUTO
        self.gate_since, self.gate_deadline = self.fresh_since, None
        task = self.task
        step = task.current_step() if task else None
        fresh = f"{seconds(self.fresh_since)}초 이후 관측"
        if self.outstanding is not None:
            self.query_due = True
            detail = f"최종 응답을 못 받은 {self.outstanding.cmd_id}를 로봇 저널에 조회"
        elif step is not None and step.status is StepStatus.VERIFYING:
            step.since, step.deadline = max(step.since, self.fresh_since), tick + _verify_ticks(step.post)
            detail = f"단계 {step.index} {step.skill.name}를 {fresh}으로 다시 판정"
        elif step is None and task is not None and task.verify_since is not None:
            task.verify_since = max(task.verify_since, self.fresh_since)
            task.verify_deadline = tick + _verify_ticks(task.success)
            detail = f"작업 성공 조건을 {fresh}으로 다시 확인"
        else:
            detail = "보낸 명령 없음"
        self._action(tick, task, "RECONCILE", "L2", f"링크 UP → {detail}. 다음 작업 명령은 재개 조건(A8)을 먼저 확인")

    # --- one tick ---------------------------------------------------------------------

    def advance(self, tick: int, out: list[Message]) -> None:
        while self.mode is Mode.AUTO:
            if self.query is None and (self.query_due or (self.requery_at is not None and tick >= self.requery_at)):
                self._send_query(tick, out)
                return
            if self.query is not None:
                return
            if self.task is None and not self._start_next(tick):
                return
            task = self.task
            step = task.current_step()
            if step is None:
                if not self._verify_task(tick, task):
                    return
                continue
            if step.status is StepStatus.CLEARING and self.resend is not None:
                cmd, self.resend = dataclasses.replace(self.resend, tick=tick), None
                self._dispatch(tick, task, step, cmd, out, resend=True)
                return
            if step.status is StepStatus.PENDING:
                if self.gate_since is not None and not self._resume_check(tick, task, step):
                    return
                self._send(tick, task, step, out)
                return
            if step.status is StepStatus.VERIFYING and self._verify_step(tick, task, step, out):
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

    def _new_cmd_id(self) -> str:
        cmd_id = f"{self.robot}-{self._next_cmd:04d}"
        self._next_cmd += 1
        return cmd_id

    def _send(self, tick: int, task: TaskRun, step: StepRun, out: list[Message]) -> None:
        resend = self.resend is not None
        if resend:  # J1: the same execution again, the robot never got it
            cmd = dataclasses.replace(self.resend, tick=tick)
            self.resend = None
            step.attempts[-1]["resent"] = seconds(tick)
        else:
            attempt, variant = len(step.attempts) + 1, step.next_variant()
            cmd = Command(self._new_cmd_id(), self.robot, task.run_id, step.index, step.skill.name, step.args, tick,
                          attempt, variant)
            step.attempts.append({"attempt": attempt, "cmd_id": cmd.cmd_id, "variant": variant, "sent": seconds(tick)})
            step.cmd_id, step.cleared = cmd.cmd_id, False
        step.status, step.sent_at = StepStatus.IN_FLIGHT, tick
        step.response = step.received_at = step.deadline = None
        self._dispatch(tick, task, step, cmd, out, resend)

    def _dispatch(self, tick: int, task: TaskRun, step: StepRun, cmd: Command, out: list[Message],
                  resend: bool = False) -> None:
        self.outstanding = cmd
        out.append(cmd)
        skill = self.ctx.catalog.skills[cmd.skill]
        self._event(tick, "CMD", cmd_id=cmd.cmd_id, task_run=task.run_id, step=step.index, of=len(task.steps),
                    skill=cmd.skill, action=skill.action, args=cmd.args, attempt=cmd.attempt,
                    max_attempts=step.max_attempts, variant=cmd.variant, purpose=cmd.purpose, resend=resend)

    def _send_clear_view(self, tick: int, task: TaskRun, step: StepRun, out: list[Message]) -> None:
        cmd = Command(self._new_cmd_id(), self.robot, task.run_id, step.index, step.skill.clear_view, {}, tick,
                      len(step.attempts), None, CLEAR_VIEW)
        step.status, step.cleared = StepStatus.CLEARING, True
        self._dispatch(tick, task, step, cmd, out)

    def _send_query(self, tick: int, out: list[Message]) -> None:
        cmd_id = self.outstanding.cmd_id
        self.query, self.query_due, self.requery_at = cmd_id, False, None
        out.append(JournalQuery(cmd_id, self.robot, tick))
        self._event(tick, "QUERY", cmd_id=cmd_id, task_run=self.task.run_id if self.task else None)

    def _final(self, tick: int, cmd: Command, response: Response, since: int) -> None:
        """The final response to the outstanding command, live or from the journal (J3)."""
        self.outstanding, self.requery_at = None, None
        task = self.task
        step = task.current_step()
        if cmd.purpose == CLEAR_VIEW:
            self.fresh_since = max(self.fresh_since, since)
            step.status, step.since = StepStatus.VERIFYING, max(step.since, since)
            step.deadline = tick + _verify_ticks(step.post)
            self._action(tick, task, "RE_VERIFY", "C1", f"{cmd.cmd_id} {cmd.skill} {response.status} → "
                         f"{seconds(step.since)}초 이후 관측으로 단계 {step.index} 판정")
            return
        step.response, step.received_at, step.status = response, tick, StepStatus.VERIFYING
        step.since = max(since, self.fresh_since)
        step.deadline = tick + _verify_ticks(step.post)
        step.attempts[-1].update(response=response.status, reason=response.reason, responded=seconds(response.tick))

    def _verify_step(self, tick: int, task: TaskRun, step: StepRun, out: list[Message]) -> bool:
        """True when the loop can go on in this tick (step done, or a retry to send)."""
        kinds = [k for k in step.skill.evidence if k in self.installed]
        since, sensors = step.since, self.ctx.catalog.sensors
        post = check_all(step.post, self.robot, self.ctx.belief, kinds, since, sensors)
        pre = check_all(step.pre, self.robot, self.ctx.belief, kinds, since, sensors)
        outcome = classify(combine(post), combine(pre), tick >= step.deadline)
        if outcome is None:
            hidden = [c for c in post + pre if c.cause == "hidden"]
            if hidden and step.skill.clear_view and not step.cleared:
                self._action(tick, task, "CLEAR_VIEW", "C1",
                             f"판정에 필요한 대상이 가려짐 → {step.skill.clear_view}로 시야를 확보한 뒤 그 이후 관측으로 판정 (대상 상태는 바꾸지 않는 동작)",
                             evidence=[c.to_dict() for c in hidden])
                self._send_clear_view(tick, task, step, out)
            return False
        verdict = verdict_for(step.response.status, outcome)
        decision = decide(outcome, step.skill.rerun, step.max_attempts - len(step.attempts))
        step.attempts[-1].update(verdict=verdict.rule, outcome=outcome.value)
        self._event(tick, "VERDICT", scope="step", task_run=task.run_id, step=step.index, of=len(task.steps),
                    skill=step.skill.name, cmd_id=step.cmd_id, attempt=len(step.attempts),
                    max_attempts=step.max_attempts, response=step.response.status, reason=step.response.reason,
                    rule=verdict.rule, verdict=verdict.name, outcome=outcome.value, since=seconds(since),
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

    def _resume_check(self, tick: int, task: TaskRun, step: StepRun) -> bool:
        """After an outage, the first task command waits until its start condition is observed true."""
        if self.gate_deadline is None:
            self.gate_deadline = tick + VERIFY_TICKS
        kinds = [k for k in step.skill.evidence if k in self.installed]
        checks = check_all(step.pre, self.robot, self.ctx.belief, kinds, self.fresh_since, self.ctx.catalog.sensors)
        if resume_point(task) is not step:
            decision = resume_decision(Truth.FALSE, True)
        else:
            decision = resume_decision(combine(checks), tick >= self.gate_deadline)
        if decision is None:
            return False
        if decision.act is Act.ESCALATE:
            self._escalate(tick, task, step, START_NOT_CONFIRMED, None, decision, checks)
            return False
        self.gate_since = self.gate_deadline = None
        earlier = {1: "앞선 단계 없음", 2: "단계 1 완료"}.get(step.index, f"단계 1–{step.index - 1} 완료")
        self._action(tick, task, "RESUME", decision.rule,
                     f"단계 {step.index}/{len(task.steps)} {step.skill.name}부터: {earlier}, 시작 조건이 "
                     f"{seconds(self.fresh_since)}초 이후 관측으로 참", evidence=[c.to_dict() for c in checks])
        return True

    def _verify_task(self, tick: int, task: TaskRun) -> bool:
        if task.verify_since is None:
            task.status = "VERIFYING"
            task.verify_since = max([step.since for step in task.steps] + [self.fresh_since])
            task.verify_deadline = tick + _verify_ticks(task.success)
        checks = check_all(task.success, self.robot, self.ctx.belief, self.installed, task.verify_since, self.ctx.catalog.sensors)
        verdict = judge_task(combine(checks), tick >= task.verify_deadline)
        if verdict is None:
            return False
        self._event(tick, "VERDICT", scope="task", task_run=task.run_id, rule=verdict.rule, verdict=verdict.name,
                    since=seconds(task.verify_since), evidence=[c.to_dict() for c in checks])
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
        self.gate_since = self.gate_deadline = None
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
        elif outcome is None:  # the resume check failed before sending the step
            request = "시작 조건을 확인하고 원격 조작으로 맞춘 뒤 재개를 표시"
            pre_text = ", ".join(predicate_text(p) for p in step.pre) or "없음"
            resume_when = f"조작자 재개 표시 + 단계 {step.index} 시작 조건({pre_text})이 관측으로 참 → 단계 {step.index}부터 자율 재개"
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
            "ticket": f"TK-{number:03d}", "priority": decision.priority, "task_run": task.run_id,
            "instruction": task.instruction, "step": step.index if step else None, "of": len(task.steps),
            "skill": step.skill.name if step else None, "action": step.skill.action if step else None,
            "rerun": step.skill.rerun if step else None, "verdict": f"{verdict.rule} {verdict.name}",
            "outcome": outcome.value if outcome else None, "why": decision.why,
            "attempts": [dict(a) for a in step.attempts] if step else [],
            "observations": [c.to_dict() for c in checks], "must_not": must_not, "request": request,
            "resume_when": resume_when, "opened": seconds(tick),
        }
        self.ctx.tickets.append({"robot": self.robot, **ticket})
        return ticket

    def _situation(self) -> str:
        task = self.task
        step = task.current_step() if task else None
        if step is None:
            return "진행 중인 단계 없음" if task is None else f"{task.run_id} 작업 성공 조건 확인 중"
        where = f"{task.run_id} 단계 {step.index}/{len(task.steps)} {step.skill.name}"
        if self.outstanding is not None:
            return f"{where}: {self.outstanding.cmd_id}의 최종 응답을 못 받음 → 결과 모름"
        if step.status is StepStatus.VERIFYING:
            return f"{where}: 응답 {step.response.status}, 관측으로 판정 중"
        return f"{where}: 보내기 전"

    def _action(self, tick: int, task: TaskRun | None, action: str, rule: str, detail: str,
                evidence: list[dict[str, Any]] | None = None) -> None:
        fields: dict[str, Any] = {"task_run": task.run_id if task else None, "action": action, "rule": rule, "detail": detail}
        if evidence is not None:
            fields["evidence"] = evidence
        self._event(tick, "ACTION", **fields)

    def _event(self, tick: int, kind: str, **fields: object) -> None:
        self.ctx.log.event(tick, self.robot, kind, **fields)


START_NOT_CONFIRMED = Verdict("G1", "START_NOT_CONFIRMED", "재개할 단계의 시작 조건이 관측으로 참이 아님")


def _verify_ticks(predicates: list[Predicate]) -> int:
    return VERIFY_TICKS + max((hold_ticks(p) for p in predicates), default=0)
