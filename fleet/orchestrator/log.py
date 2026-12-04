"""The orchestrator's event log (events.jsonl) and its one-screen text form.

Every event has t (virtual seconds), seq, robot and kind. Kinds:
    PLAN     the robot's task queue at the start
    TASK     a task run starts
    CMD      a command sent: cmd_id, task_run, step, of, skill, action, args, attempt, max_attempts, variant
    RESP     a response received: cmd_id, status, reason, signals, sent (when the robot sent it)
    VERDICT  a judgement: scope (step or task), rule, verdict, outcome, evidence (post checks and
             their readings), pre (pre checks, when the outcome is not DONE)
    ACTION   what the orchestrator does next: action, rule (A1..A9, T1, L1, L2, J1..J3, C1), detail,
             evidence (checks behind a clear view or a resume)
    TICKET   an operator ticket (docs/stage-3.md)
    HB_MISS  a heartbeat was not received by its due time: missed, of, due, last_rx (our clock)
    LINK     DOWN after the last allowed miss, or UP on a heartbeat: last_rx, sent (robot clock)
    QUERY    a JournalQuery sent for a command whose final response never arrived
    JOURNAL  the robot's answer: status, stored response
    IDLE     the robot's queue is empty
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from fleet.jsonlog import JsonlLog
from fleet.protocol import seconds


class EventLog:
    def __init__(self, path: Path | str | None = None, echo: Callable[[str], None] | None = None,
                 echo_robots: set[str] | None = None):
        self._log = JsonlLog(path)
        self._seq = 0
        self._echo = echo
        self._echo_robots = echo_robots  # print only these robots' events; the file always gets every event

    @property
    def records(self) -> list[dict[str, Any]]:
        return self._log.records

    def event(self, tick: int, robot: str, kind: str, **fields: Any) -> dict[str, Any]:
        record = self._log.write({"t": seconds(tick), "seq": self._seq, "robot": robot, "kind": kind, **fields})
        self._seq += 1
        if self._echo is not None and (self._echo_robots is None or robot in self._echo_robots):
            for line in format_event(record):
                self._echo(line)
        return record

    def close(self) -> None:
        self._log.close()


MARK = {"TRUE": "✓", "FALSE": "✗", "UNKNOWN": "?", "WAITING": "…"}


def format_event(e: dict[str, Any]) -> list[str]:
    head = f"t={e['t']:7.1f}  {e['robot']:<2}  {e['kind']:<8} "
    kind = e["kind"]
    if kind == "PLAN":
        return [head + " → ".join(e["tasks"]) if e["tasks"] else head + "(no tasks)"]
    if kind == "TASK":
        return [head + f"START {e['task_run']}  {e['instruction']}  ({e['steps']} steps)"]
    if kind == "CMD":
        args = " ".join(f"{k}={_short(v)}" for k, v in e["args"].items())
        retry = f"  attempt {e['attempt']}/{e['max_attempts']} variant={e['variant']}" if e.get("attempt", 1) > 1 else ""
        resend = "  RESEND same cmd_id" if e.get("resend") else ""
        if e.get("purpose") == "clear_view":
            return [head + f"{e['cmd_id']}  {e['task_run']} {e['step']}/{e['of']} {e['skill']} (시야 확보, 작업 단계 아님){resend}"]
        return [head + f"{e['cmd_id']}  {e['task_run']} {e['step']}/{e['of']} {e['skill']} ({e['action']})  {args}{retry}{resend}"]
    if kind == "HB_MISS":
        return [head + f"{e['missed']}/{e['of']}  heartbeat due by {e['due']} not received (last received {e['last_rx']})"]
    if kind == "LINK":
        if e["state"] == "DOWN":
            return [head + f"DOWN  {e['missed']} heartbeats missed (last received {e['last_rx']}, sent {e['last_sent']})"]
        if e.get("first"):
            return [head + f"UP  first heartbeat (sent {e['sent']})"]
        return [head + f"UP  heartbeat sent {e['sent']} received after silence since {e['silent_since']}"]
    if kind == "QUERY":
        return [head + f"JournalQuery {e['cmd_id']}"]
    if kind == "JOURNAL":
        stored = e.get("response")
        detail = f"  stored response {stored['status']} sent {stored['sent']}" if stored else ""
        if stored and stored.get("reason"):
            detail += f": {stored['reason']}"
        return [head + f"{e['cmd_id']} {e['status']}{detail}"]
    if kind == "RESP":
        detail = f"  {e['reason']}" if e.get("reason") else ""
        stale = "  (not the current command)" if e.get("stale") else ""
        return [head + f"{e['cmd_id']} {e['status']}{detail}{stale}"]
    if kind == "VERDICT":
        if e["scope"] == "step":
            where = f"{e['task_run']} {e['step']}/{e['of']} {e['skill']}"
            if e.get("attempt", 1) > 1:
                where += f" attempt {e['attempt']}/{e['max_attempts']}"
        else:
            where = f"{e['task_run']} task"
        outcome = f" ({e['outcome']})" if e.get("outcome") not in (None, "DONE") else ""
        response = f"  response {e['response']}" + (f": {e['reason']}" if e.get("reason") else "") if outcome else ""
        lines = [head + f"{e['rule']} {e['verdict']}{outcome}  {where}{response}"]
        pre = e.get("pre") or []
        for label, items in (("post " if pre else "", e["evidence"]), ("pre  ", pre)):
            for item in items:
                seen = ", ".join(f"{r['subject']}.{r['field']}={_short(r['value'])} [{r['sensor']} {r['t']}]" for r in item["readings"])
                note = f"  ({item['note']})" if item.get("note") else ""
                lines.append(" " * 23 + f"{label}{MARK[item['result']]} {item['check']}   {seen}{note}")
        return lines
    if kind == "ACTION":
        lines = [head + f"{e['action']} [{e['rule']}]  {e['detail']}"]
        for item in e.get("evidence") or []:
            seen = ", ".join(f"{r['subject']}.{r['field']}={_short(r['value'])} [{r['sensor']} {r['t']}]" for r in item["readings"])
            note = f"  ({item['note']})" if item.get("note") else ""
            lines.append(" " * 23 + f"{MARK[item['result']]} {item['check']}   {seen}{note}")
        return lines
    if kind == "TICKET":
        where = f"{e['task_run']} step {e['step']}/{e['of']} {e['skill']}" if e.get("step") else f"{e['task_run']} task"
        lines = [head + f"{e['ticket']} {e['priority']}  {where}  {e['verdict']}"]
        lines += [" " * 23 + f"하면 안 됨: {item}" for item in e["must_not"]]
        lines.append(" " * 23 + f"요청: {e['request']}")
        lines.append(" " * 23 + f"재개 조건: {e['resume_when']}")
        return lines
    if kind == "IDLE":
        return [head + "queue empty"]
    return [head + str({k: v for k, v in e.items() if k not in ("t", "seq", "robot", "kind")})]


def _short(value: Any) -> str:
    if isinstance(value, list):
        return "[" + ",".join(str(v) for v in value) + "]"
    return "-" if value is None else str(value)
