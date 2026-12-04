"""The fleet view: how each of the four robots is handled right now, and why (docs/stage-5.md).

Robots work in separate domains, so a task is never moved to another robot. Reassigning
means changing the order of one robot's tasks (R1) or who carries out a step (R2).

    유지  K1  runs its own tasks autonomously (retries, and the check after the operator, included)
    보류  H1  link down, result unknown: no commands; reconciles on its own when the link is
              back. Not queued for the operator, who cannot teleoperate without a link
    보류  H2  waits for the operator (P1, or no independent task to do first)
    재배정 R1  a P2 ticket's task is put off and an independent task runs first
    재배정 R2  the operator is carrying out the step by teleoperation
    완료  --  the work order is done

Derived from the orchestrator's own state only: loop modes, tasks, tickets, the desk.
"""

from __future__ import annotations

from typing import Any


def fleet_view(loops: dict[str, Any], desk: Any) -> list[dict[str, Any]]:
    return [_view(robot, loop, desk) for robot, loop in loops.items()]


def _view(robot: str, loop: Any, desk: Any) -> dict[str, Any]:
    mode = loop.mode.value
    task = loop.task
    run = task.run_id if task else None
    if mode == "IDLE":
        return _row(robot, "완료", "--", None, "작업 지시를 모두 마침")
    if mode == "LINK_HOLD":
        return _row(robot, "보류", "H1", run, f"링크 DOWN, {loop.situation()} → 명령을 보내지 않고 재연결 뒤 자율 재조정. "
                                             "링크가 없어 원격 조작도 할 수 없으므로 조작자 대기열에 올리지 않음")
    if mode == "TELEOP":
        return _row(robot, "재배정", "R2", run, f"{loop.ticket['ticket']} 조작자가 원격 조작으로 수행 중. 이 로봇에는 명령을 보내지 않음")
    if mode == "HOLD":
        ticket = loop.ticket
        if ticket is None:
            return _row(robot, "보류", "H2", run, loop.hold_reason)
        k, n = desk.position(ticket["ticket"])
        place = f"대기열 {k}/{n}" if k else "배정 대기"
        return _row(robot, "보류", "H2", run, f"{ticket['ticket']} {ticket['priority']} 조작자 대기 ({place}): {loop.hold_reason}")
    if loop.after_operator is not None:
        return _row(robot, "유지", "K1", run, f"{loop.ticket['ticket']} 조작자 완료 보고 → 목표 상태를 관측으로 확인한 뒤 자율 재개")
    if loop.deferred:
        put_off = ", ".join(f"{t.run_id} ({record['ticket']} P2)" for t, record in loop.deferred)
        return _row(robot, "재배정", "R1", run, f"{put_off}를 미루고 {run} 먼저: 자원이 겹치지 않고 대상이 작업 전 상태라 "
                                               "기다려도 안전. 이 작업이 끝나는 경계에서 조작자에게 넘김")
    if loop.query is not None or loop.query_due:
        return _row(robot, "유지", "K1", run, f"재연결 뒤 자율 재조정: {loop.situation()} → 로봇 저널 조회")
    step = task.current_step() if task else None
    doing = f"{run} 단계 {step.index}/{len(task.steps)} {step.skill.name}" if step else (f"{run} 작업 성공 조건 확인" if run else "다음 작업 준비")
    if step is not None and len(step.attempts) > 1:
        doing += f", 재시도 {len(step.attempts)}/{step.max_attempts}"
    return _row(robot, "유지", "K1", run, f"{doing} 자율 수행")


def _row(robot: str, decision: str, rule: str, task_run: str | None, reason: str) -> dict[str, Any]:
    return {"robot": robot, "decision": decision, "rule": rule, "task_run": task_run, "reason": reason}
