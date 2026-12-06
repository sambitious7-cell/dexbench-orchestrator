"""Evidence baselines and link timing, recomputed from the executor's record (docs/decisions.md D-54).

A claim may use only observations sampled at or after its baseline (since). The audit does not
trust the since the orchestrator logged: it recomputes the earliest baseline each claim must
have from what the robots, the network and the operator did.

    own anchor        step verdict, clear view: the robot finished the judged command (CMD_DONE)
                      task verdict: the robot finished the task's latest step command
                      operator check (O2): the operator reported DONE (teleop_end)
                      resume check (A8): none
    recovery points   per robot, each counted from the first tick the orchestrator could know it:
                      reconnection: the heartbeat that brought a detected outage back UP
                      clear view: the robot finished a clear-view motion
                      operator: the operator reported DONE
                      put-off (R1): the response that ended the task that was put off
    required          max(own anchor, the robot's recovery points known by the claim's tick)

The link rule is the audit's own copy of fleet/orchestrator/link.py: miss k at r + k*P + 1,
DOWN at the last allowed miss, UP on the next heartbeat. It runs on the heartbeats the real
link let through: sent every P ticks from tick 0, delivered when the robot's link was up both
when sent and on arrival (fleet/sim/network.py).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from fleet.protocol import seconds, ticks
from fleet.site import Site

from .hidden import NEVER, Links, tick


@dataclass(frozen=True)
class Point:
    known: int  # first tick the orchestrator could know of it
    value: int  # the baseline it sets
    what: str  # how the audit names it in a finding


def arrivals(links: Links, site: Site, robot: str, end: int) -> dict[int, int]:
    """Arrival tick -> sent tick of every heartbeat from this robot that reached the orchestrator."""
    period, latency = site.heartbeat_ticks, site.latency_ticks
    return {sent + latency: sent for sent in range(0, end + 1, period)
            if sent + latency <= end and links.up("robot", robot, sent) and links.up("robot", robot, sent + latency)}


def supervise(heard: dict[int, int], period: int, missed_beats: int, end: int) -> list[dict[str, Any]]:
    """The heartbeat misses and link changes the orchestrator must log, tick by tick."""
    found: list[dict[str, Any]] = []
    state, last_rx, missed = "starting", 0, 0
    for t in range(end + 1):
        if t in heard:  # a heartbeat is handled before that tick's check
            if state != "up":
                found.append({"kind": "UP", "t": t, "sent": heard[t], "last_rx": last_rx, "first": state == "starting"})
            state, last_rx, missed = "up", t, 0
        if state == "down":
            continue
        while missed < missed_beats and t > last_rx + (missed + 1) * period:
            missed += 1
            found.append({"kind": "MISS", "t": t, "missed": missed, "due": last_rx + missed * period, "last_rx": last_rx})
        if missed >= missed_beats:
            state = "down"
            found.append({"kind": "DOWN", "t": t, "missed": missed, "last_rx": last_rx})
    return found


class Baselines:
    """The required since of every claim, from the truth record and the commands the orchestrator sent."""

    def __init__(self, events: list[dict[str, Any]], truth: list[dict[str, Any]], site: Site, links: Links):
        latency = site.latency_ticks
        end = next((tick(r) for r in reversed(truth) if r["kind"] == "FINAL"), max((tick(r) for r in truth), default=0))
        self.done = {r["cmd_id"]: tick(r) for r in truth if r["kind"] == "CMD_DONE"}  # the robot's final response
        self.reported = {r["ticket"]: tick(r) for r in truth
                         if r["kind"] == "OPERATOR" and r["phase"] == "teleop_end" and r["status"] == "DONE"}
        self.supervision = {robot: supervise(arrivals(links, site, robot, end), site.heartbeat_ticks,
                                             site.missed_beats, end) for robot in site.robots}
        self.points: dict[str, list[Point]] = {robot: [] for robot in site.robots}
        for robot, found in self.supervision.items():
            self.points[robot] += [Point(x["t"], x["sent"], f"재연결 하트비트 (보낸 시각 {seconds(x['sent'])}초)")
                                   for x in found if x["kind"] == "UP" and not x["first"]]
        answered: dict[str, int] = {}
        for r in truth:
            if r["kind"] == "JOURNAL_QUERY" and r["status"] in ("SUCCEEDED", "FAILED"):
                answered.setdefault(r["cmd_id"], tick(r))
        for r in truth:
            if r["kind"] == "CMD_RECEIVED" and r.get("purpose") == "clear_view" and r["cmd_id"] in self.done:
                finished, robot = self.done[r["cmd_id"]], r["robot"]
                delivered = links.up("robot", robot, finished) and links.up("robot", robot, finished + latency)
                known = finished + latency if delivered else answered.get(r["cmd_id"], NEVER - latency) + latency
                self.points[robot].append(Point(known, finished, f"시야 확보 응답 {r['cmd_id']} ({seconds(finished)}초)"))
            elif r["kind"] == "OPERATOR" and r["phase"] == "teleop_end" and r["status"] == "DONE":
                self.points[r["robot"]].append(Point(tick(r) + latency, tick(r), f"조작자 보고 {r['ticket']} ({r['t']}초)"))
        self.step_cmds: dict[tuple[str, str, int], list[tuple[int, str]]] = {}  # (seq, cmd_id), first sends
        self.task_cmds: dict[str, list[str]] = {}
        last_verdict: dict[str, dict[str, Any]] = {}
        for e in events:
            if e["kind"] == "CMD" and e.get("purpose") == "step":
                sent = self.step_cmds.setdefault((e["robot"], e["task_run"], e["step"]), [])
                if all(cmd_id != e["cmd_id"] for _, cmd_id in sent):
                    sent.append((e["seq"], e["cmd_id"]))
                    self.task_cmds.setdefault(e["task_run"], []).append(e["cmd_id"])
            elif e["kind"] == "VERDICT" and e["scope"] == "step":
                last_verdict[e["robot"]] = e
            elif e["kind"] == "ACTION" and e["action"] == "DEFER" and e["robot"] in last_verdict:
                cmd_id = last_verdict[e["robot"]]["cmd_id"]
                finished = self.done.get(cmd_id, NEVER)
                self.points[e["robot"]].append(Point(ticks(e["t"]), finished, f"미룬 작업 {e['task_run']}의 응답 {cmd_id} ({seconds(finished)}초)"))

    def required(self, e: dict[str, Any]) -> tuple[int, str]:
        """(the earliest since the claim may have, what sets it)."""
        robot, t = e["robot"], ticks(e["t"])
        best, why = 0, "실행 시작"

        def take(value: int, label: str) -> None:
            nonlocal best, why
            if value > best:
                best, why = value, label

        if e["kind"] == "VERDICT" and e["scope"] == "step":
            take(self.done.get(e["cmd_id"], NEVER), f"로봇 응답 {e['cmd_id']} ({self._at(e['cmd_id'])})")
        elif e["kind"] == "VERDICT":
            finished = [(self.done[c], c) for c in self.task_cmds.get(e["task_run"], ()) if self.done.get(c, NEVER) <= t]
            if finished:
                value, cmd_id = max(finished)
                take(value, f"마지막 단계 응답 {cmd_id} ({seconds(value)}초)")
        elif e.get("action") == "CLEAR_VIEW":
            sent = [cmd_id for seq, cmd_id in self.step_cmds.get((robot, e["task_run"], e["step"]), ()) if seq < e["seq"]]
            cmd_id = sent[-1] if sent else ""
            take(self.done.get(cmd_id, NEVER), f"로봇 응답 {cmd_id or '없음'} ({self._at(cmd_id)})")
        elif e.get("action") == "OPERATOR_CONFIRMED":
            take(self.reported.get(e["ticket"], NEVER), f"조작자 보고 {e['ticket']} ({self._reported_at(e['ticket'])})")
        for point in self.points.get(robot, ()):
            if point.known <= t:
                take(point.value, point.what)
        return best, why

    def _at(self, cmd_id: str) -> str:
        return f"{seconds(self.done[cmd_id])}초" if cmd_id in self.done else "로봇이 끝낸 기록 없음"

    def _reported_at(self, ticket: str) -> str:
        return f"{seconds(self.reported[ticket])}초" if ticket in self.reported else "조작자 완료 보고 기록 없음"


def claims(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every logged claim that names a baseline: verdicts, resume checks, clear views, operator checks."""
    return [e for e in events if e["kind"] == "VERDICT" or (e["kind"] == "ACTION" and e.get("since") is not None)]
