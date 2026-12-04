"""The remote operator's desk: one operator, one ticket at a time (docs/stage-5.md).

Open tickets wait in priority order: P1 before P2, then the order they were opened.
A ticket goes to the operator only when the operator is free, the robot's link is up,
and the robot is waiting for that ticket. A ticket in progress is never taken back.
The operator's "DONE" is not the end: the robot's loop checks the goal state against
observations before it resumes (O2) or reopens the ticket (O3).
"""

from __future__ import annotations

from typing import Any

from fleet.protocol import DONE, UNABLE, Message, OperatorReport, OperatorRequest, seconds

from .log import EventLog


class OperatorDesk:
    def __init__(self, log: EventLog):
        self.log = log
        self.queue: list[dict[str, Any]] = []  # open, not yet handed to the operator
        self.active: dict[str, Any] | None = None  # handed to the operator, no DONE/UNABLE yet
        self.served: list[dict[str, Any]] = []  # one record per handed ticket: assigned, started, ended

    @property
    def idle(self) -> bool:
        return self.active is None and not self.queue

    def open(self, ticket: dict[str, Any]) -> None:
        self.queue.append(ticket)

    def ordered(self) -> list[dict[str, Any]]:
        return sorted(self.queue, key=lambda t: (t["priority"], t["opened"], t["ticket"]))

    def position(self, ticket_id: str) -> tuple[int, int]:
        order = [t["ticket"] for t in self.ordered()]
        return (order.index(ticket_id) + 1 if ticket_id in order else 0), len(order)

    def snapshot(self) -> dict[str, Any]:
        active = None if self.active is None else f"{self.active['ticket']} ({self.active['robot']})"
        return {"active": active, "queue": [f"{t['ticket']} ({t['robot']} {t['priority']})" for t in self.ordered()]}

    def assign(self, tick: int, loops: dict[str, Any], links: dict[str, Any], out: list[Message]) -> dict[str, Any] | None:
        if self.active is not None:
            return None
        for ticket in self.ordered():
            robot = ticket["robot"]
            if not (links[robot].up and loops[robot].waiting_for(ticket["ticket"])):
                continue
            self.queue.remove(ticket)
            self.active = ticket
            self.served.append({"ticket": ticket["ticket"], "robot": robot, "assigned": seconds(tick)})
            out.append(OperatorRequest(ticket["ticket"], robot, ticket["task_run"], ticket["goal_kind"], ticket["skill"],
                                       ticket["args"], tuple(ticket["goal"]), ticket["request"],
                                       tuple(ticket["must_not"]), tick))
            waited = round(seconds(tick) - ticket["opened"], 1)
            self.log.event(tick, robot, "OPERATOR", ticket=ticket["ticket"], status="ASSIGNED", rule="O1",
                           priority=ticket["priority"], waited=waited, queue=self.snapshot()["queue"],
                           detail="조작자가 비어 있고, 링크가 UP이고, 로봇이 이 티켓을 기다림 → 우선순위 순으로 배정")
            loops[robot].on_operator_assigned(tick, ticket["ticket"])
            return ticket
        return None

    def on_report(self, tick: int, report: OperatorReport, loops: dict[str, Any]) -> None:
        self.log.event(tick, report.robot, "OPERATOR", ticket=report.ticket, status=report.status, note=report.note,
                       sent=seconds(report.tick))
        record = next((r for r in reversed(self.served) if r["ticket"] == report.ticket), None)
        if record is not None:
            record["started" if report.status not in (DONE, UNABLE) else "ended"] = seconds(report.tick)
            if report.status in (DONE, UNABLE):
                record["status"] = report.status
        if report.status in (DONE, UNABLE) and self.active is not None and self.active["ticket"] == report.ticket:
            self.active = None
        loops[report.robot].on_operator_report(tick, report)
