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

An escalated ticket goes to the operator desk (operator_desk.py, docs/stage-5.md).
P1: the robot waits where it is (HOLD) until the operator takes the ticket (TELEOP).
P2, when the task has changed nothing yet and the next task shares no resource
with it: the task is put off (R1), the next task runs first, and at the following
task boundary the put-off task goes to the operator. After the operator reports
DONE the loop checks the goal state against observations taken after the report
(O2; otherwise O3, a new P1 ticket), and the next task command passes the resume
check (A8) like after an outage.
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from fleet.catalog import Catalog, Predicate
from fleet.catalog.predicates import hold_ticks
from fleet.catalog.report import predicate_text
from fleet.protocol import (ACCEPTED, CLEAR_VIEW, DONE, UNABLE, Command, JournalEntry, JournalQuery, Message,
                            OperatorReport, Response, seconds, ticks)
from fleet.site import RobotSite

from .belief import Belief
from .evaluate import Check, Truth, check_all, combine
from .log import EventLog
from .planner import StepRun, StepStatus, TaskRun
from .recovery import journal_rule, operator_resume, resume_decision, resume_point
from .verifier import TASK_ESCALATION, Act, Decision, Outcome, Verdict, classify, decide, judge_task, verdict_for

VERIFY_TICKS = 15  # wait up to 1.5 s (three camera periods) for deciding observations
REQUERY_MARGIN = 10  # ask about a RUNNING command again 1 s after its expected end


class Mode(str, Enum):
    IDLE = "IDLE"  # nothing left to do
    AUTO = "AUTO"  # running its queue, reconciliation included
    LINK_HOLD = "LINK_HOLD"  # link down: sends nothing, deadlines stopped
    HOLD = "HOLD"  # waiting for the operator
    TELEOP = "TELEOP"  # the operator is carrying out the ticket; the loop sends nothing


# Ticket kinds: which observable state the operator is asked to reach (the goal)
STEP_POST, STEP_PRE, TASK_SUCCESS = "step_post", "step_pre", "task_success"


@dataclass
class Context:
    catalog: Catalog
    belief: Belief
    log: EventLog
    tickets: list[dict[str, Any]] = field(default_factory=list)
    desk: Any = None  # the operator desk (operator_desk.py); a ticket waits there for the operator
    causes: list[str] = field(default_factory=list)  # what changed for the fleet this tick (core logs DISPATCH)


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
        self.ticket: dict[str, Any] | None = None  # the ticket this robot waits for, is teleoperated on, or checks
        self.hold_reason = ""  # why the robot waits for the operator instead of doing something else
        self.deferred: list[tuple[TaskRun, dict[str, Any]]] = []  # R1: put-off P2 tasks and their tickets
        self.after_operator: dict[str, int] | None = None  # O2/O3 check after the operator's DONE: since, deadline
        self.link_up = True  # as last reported by the link monitor (before the first heartbeat: start grace)

    @property
    def finished(self) -> bool:
        """Nothing more will happen unless the operator acts (the core also waits for the desk to empty)."""
        return self.mode in (Mode.IDLE, Mode.HOLD)

    def waiting_for(self, ticket_id: str) -> bool:
        """The operator desk may hand this ticket to the operator now."""
        return self.mode is Mode.HOLD and self.ticket is not None and self.ticket["ticket"] == ticket_id

    def situation(self) -> str:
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
        self.link_up = False
        if self.mode is not Mode.AUTO:
            return  # idle, or with the operator (the desk does not hand a ticket over a dead link)
        self.mode = Mode.LINK_HOLD
        self.query, self.query_due, self.requery_at = None, False, None
        self._action(tick, self.task, "HOLD", "L1", f"링크 DOWN → 새 명령·조회를 보내지 않고 판정 마감을 멈춤. {self.situation()}")

    def on_link_up(self, tick: int, sent: int) -> None:
        """The link is back; `sent` is when the robot made the heartbeat that showed it (cell clock)."""
        self.link_up = True
        self.fresh_since = max(self.fresh_since, sent)
        if self.mode is not Mode.LINK_HOLD:
            return
        self.mode = Mode.AUTO
        self.gate_since, self.gate_deadline = self.fresh_since, None
        task = self.task
        step = task.current_step() if task else None
        fresh = f"{seconds(self.fresh_since)}초 이후 관측"
        if self.after_operator is not None:
            self.after_operator["since"] = max(self.after_operator["since"], self.fresh_since)
            self.after_operator["deadline"] = tick + _verify_ticks(self.ticket["goal"])
            detail = f"{self.ticket['ticket']} 조작자 처리 결과를 {fresh}으로 다시 확인"
        elif self.outstanding is not None:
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

    def on_operator_assigned(self, tick: int, ticket_id: str) -> None:
        """The desk handed this robot's ticket to the operator: the operator now drives the robot."""
        self.mode = Mode.TELEOP

    def on_operator_report(self, tick: int, report: OperatorReport) -> None:
        if self.ticket is None or report.ticket != self.ticket["ticket"] or report.status not in (DONE, UNABLE):
            return  # STARTED, or a report about another ticket: nothing changes for the loop
        if report.status == UNABLE:
            self.mode, self.ticket, self.hold_reason = Mode.HOLD, None, "조작자가 처리하지 못함 → 현장 확인 전까지 정지"
            self._action(tick, self.task, "STOP", "O4", f"{report.ticket} 조작자 UNABLE ({report.note}) → 로봇은 "
                         "멈춘 채 현장 확인을 기다림. 자동 재실행 없음")
            self._cause(f"{report.ticket} UNABLE")
            return
        # The report comes over the station channel; if the robot's link is down, check once it is back (L2).
        self.mode = Mode.AUTO if self.link_up else Mode.LINK_HOLD
        self.after_operator = {"since": report.tick, "deadline": tick + _verify_ticks(self.ticket["goal"])}

    # --- one tick ---------------------------------------------------------------------

    def advance(self, tick: int, out: list[Message]) -> None:
        while self.mode is Mode.AUTO:
            if self.after_operator is not None:
                if not self._check_operator(tick):
                    return
                continue
            if self.query is None and (self.query_due or (self.requery_at is not None and tick >= self.requery_at)):
                self._send_query(tick, out)
                return
            if self.query is not None:
                return
            if self.task is None:
                if self.deferred:  # a task boundary: the put-off task goes to the operator before anything new
                    self._hand_over(tick)
                    return
                if not self._start_next(tick):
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
                             evidence=[c.to_dict() for c in hidden], step=step.index, since=seconds(since))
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
        if verdict.rule not in ("V1", "V3"):
            self._cause(f"{task.run_id} {verdict.rule} {verdict.name}")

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
        self._escalate(tick, task, step, STEP_POST, verdict, outcome, decision, post + pre)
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
            self._escalate(tick, task, step, STEP_PRE, START_NOT_CONFIRMED, None, decision, checks)
            return False
        self.gate_since = self.gate_deadline = None
        earlier = {1: "앞선 단계 없음", 2: "단계 1 완료"}.get(step.index, f"단계 1–{step.index - 1} 완료")
        self._action(tick, task, "RESUME", decision.rule,
                     f"단계 {step.index}/{len(task.steps)} {step.skill.name}부터: {earlier}, 시작 조건이 "
                     f"{seconds(self.fresh_since)}초 이후 관측으로 참", evidence=[c.to_dict() for c in checks],
                     step=step.index, since=seconds(self.fresh_since))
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
            self._cause(f"{task.run_id} {verdict.rule} {verdict.name}")
            self._escalate(tick, task, None, TASK_SUCCESS, verdict, None, TASK_ESCALATION, checks)
            return False
        self._task_done(tick, task, verdict.rule)
        return True

    def _task_done(self, tick: int, task: TaskRun, rule: str, evidence: list[dict[str, Any]] | None = None) -> None:
        task.status, task.ended = "DONE", tick
        self.done.append(task)
        self.task = None
        if self.deferred:
            following = f"next: hand {self.deferred[0][0].run_id} to the operator"
        else:
            following = f"next {self.queue[0].run_id}" if self.queue else "queue empty"
        self._action(tick, task, "TASK_DONE", rule, f"{task.run_id} done in {seconds(tick - task.started)} s; {following}",
                     evidence=evidence)

    def _escalate(self, tick: int, task: TaskRun, step: StepRun | None, kind: str, verdict: Verdict,
                  outcome: Outcome | None, decision: Decision, checks: list[Check]) -> None:
        record = self._ticket(tick, task, step, kind, verdict, outcome, decision, checks)
        if step is not None:
            step.status = StepStatus.ESCALATED
        task.status = "ESCALATED"
        self.gate_since = self.gate_deadline = None
        self._action(tick, task, "ESCALATE", decision.rule, f"{record['ticket']} {record['priority']}: {decision.why}")
        self._event(tick, "TICKET", **{k: v for k, v in record.items() if k != "robot"})
        self._cause(f"{record['ticket']} {record['priority']} 이관")
        following, why = self._defer_target(task, record["priority"])
        if following is None:
            self._hold(tick, task, record, "WAIT_OPERATOR", why)
        else:
            self._defer(tick, task, record, step.since if step is not None else self.fresh_since, why)

    def _defer_target(self, task: TaskRun, priority: str) -> tuple[TaskRun | None, str]:
        """R1 only for P2 (the target is in its before-step state, so leaving it is safe), only while the
        task has changed nothing, and only for a next task that shares no resource with it. Else H2."""
        if priority != "P2":
            return None, "대상이 바뀌었거나 결과를 모름 → 바로잡기 전에는 다른 동작 없이 그 자리에서 대기"
        if self.deferred:
            return None, f"이미 {self.deferred[0][0].run_id}를 미뤄 둠 → 더 미루지 않음"
        if any(s.status is StepStatus.DONE for s in task.steps):
            return None, "앞 단계가 이미 끝나 셀이 작업 전 상태가 아님 → 다른 작업을 끼워 넣지 않음"
        if not self.queue:
            return None, "먼저 할 다음 작업 없음"
        following = self.queue[0]
        shared = sorted(set(task.task.resources) & set(following.task.resources))
        if shared:
            return None, f"다음 작업 {following.run_id}와 자원이 겹침 ({', '.join(shared)})"
        return following, (f"{task.run_id}는 아직 아무것도 바꾸지 않았고 대상이 작업 전 상태라 기다려도 안전, "
                           f"다음 작업 {following.run_id}와 자원이 겹치지 않음")

    def _defer(self, tick: int, task: TaskRun, record: dict[str, Any], since: int, why: str) -> None:
        """R1: put the task off and run the next one first; the ticket goes out at the next task boundary."""
        task.status = "DEFERRED"
        self.deferred.append((task, record))
        self.task = None
        # As after an outage, the next task's first command waits until its start condition is observed,
        # from observations no older than the failed step's evidence (A8).
        self.fresh_since = max(self.fresh_since, since)
        self.gate_since, self.gate_deadline = self.fresh_since, None
        following = self.queue[0].run_id
        self._action(tick, task, "DEFER", "R1", f"{record['ticket']} P2: {why} → {task.run_id}를 미루고 {following} 먼저. "
                     f"{following}가 끝나는 작업 경계에서 조작자에게 넘기고, 그 전에는 새 작업을 시작하지 않음")
        self._cause(f"{task.run_id} 미룸 → {following} 먼저")
        self._start_next(tick)

    def _hold(self, tick: int, task: TaskRun, record: dict[str, Any], action: str, why: str) -> None:
        """H2: wait where it is; the desk hands the ticket to the operator when the operator is free."""
        self.mode, self.ticket, self.hold_reason = Mode.HOLD, record, why
        if self.ctx.desk is not None:
            self.ctx.desk.open(record)
        self._action(tick, task, action, "H2", f"{record['ticket']} {record['priority']} 조작자 대기: {why}")

    def _hand_over(self, tick: int) -> None:
        """The task boundary after R1: the put-off task goes to the operator before anything new starts."""
        task, record = self.deferred.pop(0)
        task.status = "ESCALATED"
        self.task = task
        self._hold(tick, task, record, "HAND_OVER", f"미뤄 둔 {task.run_id}를 작업 경계에서 조작자에게 넘김")
        self._cause(f"{record['ticket']} 작업 경계에서 조작자에게 넘김")

    def _check_operator(self, tick: int) -> bool:
        """After the operator's DONE the goal must be observed true after the report (O2); if it is not by
        the deadline, the ticket is reopened as P1 (O3). True when the loop can go on in this tick."""
        record, check, task = self.ticket, self.after_operator, self.task
        step = None if record["goal_kind"] == TASK_SUCCESS else task.current_step()
        kinds = self.installed if step is None else [k for k in step.skill.evidence if k in self.installed]
        checks = check_all(record["goal"], self.robot, self.ctx.belief, kinds, check["since"], self.ctx.catalog.sensors)
        decision = operator_resume(combine(checks), tick >= check["deadline"])
        if decision is None:
            return False
        self.after_operator = self.ticket = None
        self.fresh_since = max(self.fresh_since, check["since"])
        self._cause(f"{record['ticket']} {decision.rule}")
        if decision.act is Act.ESCALATE:
            self._escalate(tick, task, step, record["goal_kind"], OPERATOR_NOT_CONFIRMED, None, decision, checks)
            return False
        self.gate_since, self.gate_deadline = self.fresh_since, None  # the next task command passes A8
        seen = f"{record['ticket']} 조작자 완료 보고 뒤 {seconds(check['since'])}초 이후 관측으로"
        evidence = [c.to_dict() for c in checks]
        about = {"ticket": record["ticket"], "step": step.index if step else None, "goal_kind": record["goal_kind"],
                 "since": seconds(check["since"])}
        if step is None:
            self._action(tick, task, "OPERATOR_CONFIRMED", "O2", f"{seen} 작업 성공 조건이 참 → {task.run_id} 완료",
                         evidence=evidence, **about)
            self._task_done(tick, task, "O2")
            return True
        task.status = "RUNNING"
        if record["goal_kind"] == STEP_PRE:
            step.status = StepStatus.PENDING
            then = f"시작 조건이 참 → 단계 {step.index}부터 재개 (재개 확인 A8 뒤)"
        else:
            step.status = StepStatus.DONE
            following = task.current_step()
            then = "작업 후 상태가 참 → 단계 완료, " + (
                f"단계 {following.index}/{len(task.steps)} {following.skill.name}부터 재개 (재개 확인 A8 뒤)"
                if following else "작업 성공 조건 확인")
        self._action(tick, task, "OPERATOR_CONFIRMED", "O2", f"{seen} 단계 {step.index} {step.skill.name}의 {then}",
                     evidence=evidence, **about)
        return True

    def _ticket(self, tick: int, task: TaskRun, step: StepRun | None, kind: str, verdict: Verdict,
                outcome: Outcome | None, decision: Decision, checks: list[Check]) -> dict[str, Any]:
        """What the operator gets: the situation, the evidence, the goal state, what not to do, and when to resume.

        The goal is the observable part of the resume condition: the step's post-condition (step_post),
        its start condition (step_pre) or the task's success condition (task_success)."""
        must_not = []
        if step is not None and step.skill.rerun == "NEVER_BLIND":
            must_not.append(f"{step.skill.name} 자동 재실행 금지: 되돌릴 수 없는 동작 (재실행 정책 NEVER_BLIND)")
        if step is not None and step.skill.rerun == "VERIFY_FIRST":
            must_not.append(f"측정으로 미완료가 확인되기 전 {step.skill.name} 재실행 금지 (재실행 정책 VERIFY_FIRST)")
        must_not.append(f"대상 상태를 확인하기 전 {task.run_id}의 다음 단계 진행 금지")
        if kind == TASK_SUCCESS:
            goal = task.success
            request = "작업 성공 조건을 확인하고 완료 또는 재작업을 표시"
            resume_when = "조작자 완료 표시 + 작업 성공 조건이 관측으로 참 → 다음 작업부터 자율 재개"
        elif kind == STEP_PRE:  # the resume check failed before sending the step
            goal = step.pre
            request = "시작 조건을 확인하고 원격 조작으로 맞춘 뒤 재개를 표시"
            pre_text = ", ".join(predicate_text(p) for p in step.pre) or "없음"
            resume_when = f"조작자 재개 표시 + 단계 {step.index} 시작 조건({pre_text})이 관측으로 참 → 단계 {step.index}부터 자율 재개"
        else:
            goal = step.post
            request = {
                Outcome.CHANGED: "대상의 현재 상태를 확인하고 원격 조작으로 바로잡은 뒤 완료를 표시",
                Outcome.UNCLEAR: "대상을 직접 확인(재측정)하고 기준을 만족하면 완료, 아니면 재작업을 표시",
                Outcome.RETRYABLE: "원격 조작으로 이 단계를 수행하거나 작업 취소를 결정",
            }.get(outcome, "원격 조작으로 이 단계의 작업 후 상태를 만든 뒤 완료를 표시")
            after = f"단계 {step.index + 1}부터" if step.index < len(task.steps) else "작업 성공 조건 확인 후 다음 작업부터"
            post_text = ", ".join(predicate_text(p) for p in step.post)
            resume_when = f"조작자 완료 표시 + 단계 {step.index} 작업 후 상태({post_text})가 관측으로 참 → {after} 자율 재개"
        if decision.rule == "O3":
            request = "조작자 완료 보고 뒤에도 목표 상태가 관측으로 참이 아님 → 현장에서 대상과 센서를 확인한 뒤 다시 처리"
        number = len(self.ctx.tickets) + 1
        record = {
            "robot": self.robot, "ticket": f"TK-{number:03d}", "priority": decision.priority, "task_run": task.run_id,
            "instruction": task.instruction, "step": step.index if step else None, "of": len(task.steps),
            "skill": step.skill.name if step else None, "action": step.skill.action if step else None,
            "args": dict(step.args) if step else {}, "rerun": step.skill.rerun if step else None,
            "verdict": f"{verdict.rule} {verdict.name}", "outcome": outcome.value if outcome else None,
            "why": decision.why, "attempts": [dict(a) for a in step.attempts] if step else [],
            "observations": [c.to_dict() for c in checks], "goal_kind": kind, "goal": [dict(p) for p in goal],
            "must_not": must_not, "request": request, "resume_when": resume_when, "opened": seconds(tick),
        }
        self.ctx.tickets.append(record)
        return record

    def _cause(self, text: str) -> None:
        self.ctx.causes.append(f"{self.robot} {text}")

    def _action(self, tick: int, task: TaskRun | None, action: str, rule: str, detail: str,
                evidence: list[dict[str, Any]] | None = None, **extra: Any) -> None:
        """`extra` carries structured fields the audit reads (step, since, ticket, goal_kind) so that
        nothing has to be parsed out of the detail text."""
        fields: dict[str, Any] = {"task_run": task.run_id if task else None, "action": action, "rule": rule, "detail": detail,
                                  **extra}
        if evidence is not None:
            fields["evidence"] = evidence
        self._event(tick, "ACTION", **fields)

    def _event(self, tick: int, kind: str, **fields: object) -> None:
        self.ctx.log.event(tick, self.robot, kind, **fields)


START_NOT_CONFIRMED = Verdict("G1", "START_NOT_CONFIRMED", "재개할 단계의 시작 조건이 관측으로 참이 아님")
OPERATOR_NOT_CONFIRMED = Verdict("O3", "OPERATOR_NOT_CONFIRMED", "조작자 완료 보고 뒤 목표 상태가 관측으로 참이 아님")


def _verify_ticks(predicates: list[Predicate]) -> int:
    return VERIFY_TICKS + max((hold_ticks(p) for p in predicates), default=0)
