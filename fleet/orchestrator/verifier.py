"""Verdict rules: robot response + observation result → verdict.

Pure functions, so every rule can be tested without the executor. Stage 2 has the
two success rules; every other combination returns UNHANDLED and the robot holds.
Stage 3 replaces UNHANDLED with V2..V8 (docs/architecture.md section 9).
"""

from __future__ import annotations

from dataclasses import dataclass

from fleet.protocol import SUCCEEDED

from .evaluate import Truth


@dataclass(frozen=True)
class Verdict:
    rule: str
    name: str
    meaning: str

    @property
    def confirmed(self) -> bool:
        return self.name in ("CONFIRMED_SUCCESS", "TASK_SUCCESS")


V1 = Verdict("V1", "CONFIRMED_SUCCESS", "응답 SUCCEEDED, post 술어가 관측으로 참")
T1 = Verdict("T1", "TASK_SUCCESS", "모든 단계 확인, 작업 성공 조건이 관측으로 참")
UNHANDLED = Verdict("--", "UNHANDLED", "단계 2에는 이 경우의 규칙이 없음 (단계 3에서 V2~V8 추가)")

NOT_YET = (Truth.WAITING, Truth.UNKNOWN)


def judge_step(status: str, post: Truth, timed_out: bool) -> Verdict | None:
    """None means: keep waiting for observations."""
    if status == SUCCEEDED and post is Truth.TRUE:
        return V1
    if status == SUCCEEDED and post in NOT_YET and not timed_out:
        return None
    return UNHANDLED


def judge_task(success: Truth, timed_out: bool) -> Verdict | None:
    if success is Truth.TRUE:
        return T1
    if success in NOT_YET and not timed_out:
        return None
    return UNHANDLED
