"""Verdict and action rules (docs/stage-3.md, section 1).

Three pure steps, so every cell of every table can be tested without the executor:

    classify(post, pre)          -> outcome: what the observations say happened
    verdict_for(response, outcome) -> verdict: how the robot's report compares with that
    decide(outcome, rerun, left) -> decision: what to do next

The outcome comes from observations only; the response never overrides it. The
robot's reason text is logged but never branched on.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from fleet.protocol import FAILED, SUCCEEDED

from .evaluate import Truth


class Outcome(str, Enum):
    DONE = "DONE"  # post observed true
    RETRYABLE = "RETRYABLE"  # post false, pre true: the skill can start again
    CHANGED = "CHANGED"  # post false, pre false: the target was left in another state
    UNCLEAR = "UNCLEAR"  # anything else once the deadline passes


def classify(post: Truth, pre: Truth, timed_out: bool) -> Outcome | None:
    """None means: keep waiting for observations."""
    if post is Truth.TRUE:
        return Outcome.DONE
    if post is Truth.FALSE and pre is Truth.TRUE:
        return Outcome.RETRYABLE
    if post is Truth.FALSE and pre is Truth.FALSE:
        return Outcome.CHANGED
    return Outcome.UNCLEAR if timed_out else None


@dataclass(frozen=True)
class Verdict:
    rule: str
    name: str
    meaning: str

    @property
    def confirmed(self) -> bool:
        return self.rule in ("V1", "V3", "T1")


V1 = Verdict("V1", "CONFIRMED_SUCCESS", "응답 SUCCEEDED, 작업 후 상태가 관측으로 참")
V2 = Verdict("V2", "SUCCESS_NOT_OBSERVED", "응답 SUCCEEDED, 작업 후 상태가 관측으로 거짓")
V3 = Verdict("V3", "FAILURE_NOT_OBSERVED", "응답 FAILED, 작업 후 상태가 관측으로 참")
V4 = Verdict("V4", "CONFIRMED_FAILURE", "응답 FAILED, 시작 조건이 그대로 참 (대상이 작업 전 상태)")
V5 = Verdict("V5", "STATE_CHANGED", "응답 FAILED, 작업 후 상태도 시작 조건도 거짓 (대상이 바뀜)")
V6 = Verdict("V6", "FAILURE_UNVERIFIED", "응답 FAILED, 관측으로 결과를 확인할 수 없음")
V7 = Verdict("V7", "SUCCESS_UNVERIFIED", "응답 SUCCEEDED, 관측으로 결과를 확인할 수 없음")

T1 = Verdict("T1", "TASK_SUCCESS", "모든 단계 확인, 작업 성공 조건이 관측으로 참")
T2 = Verdict("T2", "TASK_NOT_MET", "모든 단계 확인, 작업 성공 조건이 관측으로 거짓")
T3 = Verdict("T3", "TASK_UNVERIFIED", "모든 단계 확인, 작업 성공 조건을 관측으로 확인할 수 없음")

_VERDICTS = {
    (SUCCEEDED, Outcome.DONE): V1,
    (SUCCEEDED, Outcome.RETRYABLE): V2,
    (SUCCEEDED, Outcome.CHANGED): V2,
    (SUCCEEDED, Outcome.UNCLEAR): V7,
    (FAILED, Outcome.DONE): V3,
    (FAILED, Outcome.RETRYABLE): V4,
    (FAILED, Outcome.CHANGED): V5,
    (FAILED, Outcome.UNCLEAR): V6,
}


def verdict_for(status: str, outcome: Outcome) -> Verdict:
    return _VERDICTS[(status, outcome)]


class Act(str, Enum):
    PROCEED = "PROCEED"
    RETRY = "RETRY"
    ESCALATE = "ESCALATE"


@dataclass(frozen=True)
class Decision:
    rule: str
    act: Act
    priority: str | None  # P1 or P2 when escalating
    why: str


def decide(outcome: Outcome, rerun: str, retries_left: int) -> Decision:
    if outcome is Outcome.DONE:
        return Decision("A1", Act.PROCEED, None, "작업 후 상태 확인")
    if outcome is Outcome.RETRYABLE:
        if retries_left > 0:
            return Decision("A2", Act.RETRY, None, "결과는 없고 시작 조건이 관측으로 참 → 같은 단계를 다음 변형으로 다시 실행")
        return Decision("A3", Act.ESCALATE, "P2", "시작 조건은 참이지만 자동 재시도를 모두 씀")
    if outcome is Outcome.CHANGED:
        if rerun == "NEVER_BLIND":
            why = "대상이 바뀐 채 남음. 되돌릴 수 없는 동작(NEVER_BLIND)이라 자동 재시도·재계획 없음"
        else:
            why = ("대상이 바뀐 채 남음. 이 단계의 시작 조건이 거짓이고 다음 단계는 이 단계 완료가 전제라 "
                   "재개 지점이 없음 (recovery.resume_point)")
        return Decision("A4", Act.ESCALATE, "P1", why)
    if rerun == "SAFE" and retries_left > 0:
        return Decision("A5", Act.RETRY, None, "결과를 확인할 수 없지만 다시 해도 무해한 동작(SAFE) → 다시 실행")
    if rerun == "SAFE":
        return Decision("A6", Act.ESCALATE, "P1", "결과를 확인할 수 없고 자동 재시도를 모두 씀")
    return Decision("A6", Act.ESCALATE, "P1",
                    f"결과를 확인할 수 없음. {rerun}라 관측으로 미완료가 확인되기 전에는 다시 실행하지 않음")


TASK_ESCALATION = Decision("A7", Act.ESCALATE, "P1", "작업 성공 조건이 관측으로 확인되지 않음")


def judge_task(success: Truth, timed_out: bool) -> Verdict | None:
    if success is Truth.TRUE:
        return T1
    if success is Truth.FALSE:
        return T2
    return T3 if timed_out else None
