"""Recovery rules after a reconnection (docs/stage-4.md): journal branches and the resume point.

Pure functions, like verifier.py, so each rule is tested without the executor.

    journal_rule(status)       J1 NOT_RECEIVED → resend the same cmd_id
                               J2 RUNNING      → wait for the final response
                               J3 SUCCEEDED / FAILED → use the stored response, do not resend
    resume_point(task)         the first step not DONE, only if every earlier step is DONE
    resume_decision(start)     A8 resume when its start condition is observed true,
                               A9 escalate when it is false or not confirmed in time

The resume point serves both reconnection and replanning. A replan after CHANGED
finds no resume point (the current step's start condition is false and later
steps need it done), so CHANGED still escalates; making new steps is out of scope.
"""

from __future__ import annotations

from dataclasses import dataclass

from fleet.protocol import FAILED, NOT_RECEIVED, RUNNING, SUCCEEDED

from .evaluate import Truth
from .planner import StepRun, StepStatus, TaskRun
from .verifier import Act, Decision


@dataclass(frozen=True)
class JournalRule:
    rule: str
    action: str
    why: str


_STORED = JournalRule("J3", "USE_STORED", "로봇이 끝낸 명령 → 저장된 응답을 최종 응답으로 쓰고 다시 보내지 않음, 결과는 새 관측으로 판정")
JOURNAL_RULES = {
    NOT_RECEIVED: JournalRule("J1", "RESEND", "로봇이 받지 못한 명령 → 시작 조건 확인(A8) 후 같은 cmd_id로 다시 보냄"),
    RUNNING: JournalRule("J2", "WAIT", "로봇이 아직 실행 중 → 최종 응답을 기다림"),
    SUCCEEDED: _STORED,
    FAILED: _STORED,
}


def journal_rule(status: str) -> JournalRule:
    return JOURNAL_RULES[status]


def resume_point(task: TaskRun) -> StepRun | None:
    """The first step that is not DONE, provided every step before it is DONE."""
    for index, step in enumerate(task.steps):
        if step.status is not StepStatus.DONE:
            return step if all(s.status is StepStatus.DONE for s in task.steps[:index]) else None
    return None


def operator_resume(goal: Truth, timed_out: bool) -> Decision | None:
    """After the operator reports DONE: the goal state must be observed before anything resumes."""
    if goal is Truth.TRUE:
        return Decision("O2", Act.PROCEED, None, "조작자 처리 뒤 목표 상태가 새 관측으로 참 → 재개")
    if goal is Truth.FALSE or timed_out:
        return Decision("O3", Act.ESCALATE, "P1", "조작자 처리 뒤에도 목표 상태가 관측으로 참이 아님 → 다시 이관")
    return None


def resume_decision(start: Truth, timed_out: bool) -> Decision | None:
    """None means: keep waiting for fresh observations of the start condition."""
    if start is Truth.TRUE:
        return Decision("A8", Act.PROCEED, None, "이전 단계가 모두 완료이고 이 단계의 시작 조건이 새 관측으로 참 → 재개")
    if start is Truth.FALSE:
        return Decision("A9", Act.ESCALATE, "P1", "재개할 단계의 시작 조건이 새 관측으로 거짓 → 재개 지점 없음")
    if timed_out:
        return Decision("A9", Act.ESCALATE, "P1", "재개할 단계의 시작 조건을 마감까지 관측으로 확인하지 못함")
    return None
