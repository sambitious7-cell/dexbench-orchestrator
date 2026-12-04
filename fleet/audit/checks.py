"""The audit checks (docs/stage-6.md): every claim in the orchestrator's log against the
executor's hidden state at the time the claim was made."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from typing import Any

from fleet.catalog import Catalog, Predicate
from fleet.catalog.predicates import reads
from fleet.catalog.report import predicate_text
from fleet.jsonlog import dumps
from fleet.protocol import ticks
from fleet.site import Site

from .hidden import HiddenWorld, Links, holds_in, occlusions, tick
from .observe import Observer, classify, explain
from .plan import STEP_POST, Plans
from .report import ABSTAINED, ERROR, OK, AuditReport, Expectation, Finding

# Fault and scenario fields that must never reach the orchestrator's log (docs/decisions.md D-24)
FAULT_KEYS = frozenset({"fault", "faults", "nth", "robot_reason", "apply", "set", "seed", "effect", "trigger",
                        "occlude", "occlusion", "link_cut", "after_s", "down_s", "until", "subjects", "hidden"})


def audit(events: list[dict[str, Any]], truth: list[dict[str, Any]], catalog: Catalog, site: Site,
          names: Sequence[str] = (), expect: dict[str, Any] | None = None) -> AuditReport:
    """Score one run. `names` are the scenario's names, which must not appear in the orchestrator's log."""
    auditor = _Auditor(events, truth, catalog, site, names)
    for check in (auditor.replay, auditor.verdicts, auditor.resumes, auditor.operator, auditor.escalations,
                  auditor.executions, auditor.link_downs, auditor.rules, auditor.blind, auditor.final,
                  auditor.freshness):
        check()
    return AuditReport(names[0] if names else "", auditor.findings, expectations(events, expect))


class _Auditor:
    def __init__(self, events, truth, catalog: Catalog, site: Site, names: Sequence[str]):
        self.events, self.truth = events, truth
        self.site, self.names = site, [n for n in names if n]
        self.world = HiddenWorld(truth)
        self.links = Links(truth)
        self.observer = Observer(catalog, site, self.world, occlusions(truth), self.links)
        self.plans = Plans(catalog)
        self.tickets = {e["ticket"]: e for e in events if e["kind"] == "TICKET"}
        self.findings: list[Finding] = []

    def add(self, check: str, result: str, event: dict[str, Any] | None, what: str, claim: str, truth: str,
            why: str = "") -> None:
        t, robot = (event["t"], event["robot"]) if event is not None else (None, None)
        self.findings.append(Finding(check, result, t, robot, what, claim, truth, why))

    def actions(self, action: str) -> list[dict[str, Any]]:
        return [e for e in self.events if e["kind"] == "ACTION" and e["action"] == action]

    def kinds(self, robot: str, evidence: Sequence[str] | None = None) -> list[str]:
        installed = self.site.robots[robot].sensors
        return list(installed) if evidence is None else [k for k in evidence if k in installed]

    def all_hold(self, preds: Sequence[Predicate], robot: str, t: int, before: bool = False) -> bool:
        return all(self.world.holds(p, robot, t, before) for p in preds)

    def values(self, preds: Sequence[Predicate], robot: str, t: int) -> str:
        """Each predicate's hidden truth and the fields behind it, for findings that are not plainly right."""
        parts = []
        for p in preds:
            fields = ", ".join(f"{r.subject}.{r.field}={self.world.value(r.subject, r.field, t)}" for r in reads(p, robot))
            parts.append(f"{predicate_text(p)}={'참' if self.world.holds(p, robot, t) else '거짓'} ({fields})")
        return "; ".join(parts)

    # --- the hidden state itself ------------------------------------------------

    def replay(self) -> None:
        what, claim = "INIT + 변경 기록", "FINAL과 같음"
        final = self.world.final
        if final is None:
            self.add("replay", ERROR, None, what, claim, "truth.jsonl에 FINAL 없음")
            return
        rebuilt = self.world.replayed()
        diff = sorted(f"{s}.{f}" for s in set(final) | set(rebuilt)
                      for f in set(final.get(s, {})) | set(rebuilt.get(s, {}))
                      if final.get(s, {}).get(f, "∅") != rebuilt.get(s, {}).get(f, "∅"))
        if diff:
            self.add("replay", ERROR, None, what, claim, f"다른 필드 {len(diff)}개", ", ".join(diff[:5]))
        else:
            self.add("replay", OK, None, what, claim, f"변경 {len(self.world.changes)}개 적용, FINAL과 같음")

    # --- judgements --------------------------------------------------------------

    def verdicts(self) -> None:
        for e in self.events:
            if e["kind"] == "VERDICT":
                (self.step_verdict if e["scope"] == "step" else self.task_verdict)(e)

    def step_verdict(self, e: dict[str, Any]) -> None:
        spec, robot = self.plans.step(e["task_run"], e["step"]), e["robot"]
        t, since = ticks(e["t"]), ticks(e["since"])
        post, pre = self.all_hold(spec.post, robot, t), self.all_hold(spec.pre, robot, t)
        truth = "DONE" if post else ("RETRYABLE" if pre else "CHANGED")
        what = f"{e['task_run']} {e['step']}/{e['of']} {spec.skill.name}"
        what += f" 시도 {e['attempt']}" if e.get("attempt", 1) > 1 else ""
        claim = f"{e['rule']} {e['outcome']}"
        if e["outcome"] != "UNCLEAR":
            if e["outcome"] == truth:
                self.add("verdict", OK, e, what, claim, truth)
            else:
                self.add("verdict", ERROR, e, what, claim, truth, self.values(spec.post + spec.pre, robot, t))
            return
        kinds = self.kinds(robot, spec.skill.evidence)
        ideal_post, why_post = self.observer.ideal(spec.post, robot, kinds, since, t)
        ideal_pre, why_pre = self.observer.ideal(spec.pre, robot, kinds, since, t)
        ideal = classify(ideal_post, ideal_pre)
        if ideal == "UNCLEAR":
            self.add("verdict", ABSTAINED, e, what, claim, truth, explain(why_post + why_pre))
        else:
            self.add("verdict", ERROR, e, what, claim, truth,
                     f"그 시각 관측으로 판정할 수 있었음 (이상적인 관측자: {ideal}): {self.values(spec.post + spec.pre, robot, t)}")

    def task_verdict(self, e: dict[str, Any]) -> None:
        spec, robot = self.plans.task(e["task_run"]), e["robot"]
        t, since = ticks(e["t"]), ticks(e["since"])
        met = self.all_hold(spec.success, robot, t)
        truth = "성공 조건 참" if met else "성공 조건 거짓"
        what, claim = f"{e['task_run']} 작업", f"{e['rule']} {e['verdict']}"
        if e["rule"] == "T3":
            seen, why = self.observer.ideal(spec.success, robot, self.kinds(robot), since, t)
            ideal = {"T": "성공 조건 참", "F": "성공 조건 거짓"}.get(seen, "모름")
            if seen == "U":
                self.add("task", ABSTAINED, e, what, claim, truth, explain(why))
            else:
                self.add("task", ERROR, e, what, claim, truth, f"그 시각 관측으로 판정할 수 있었음 (이상적인 관측자: {ideal}): {self.values(spec.success, robot, t)}")
        elif (e["rule"] == "T1") == met:
            self.add("task", OK, e, what, claim, truth)
        else:
            self.add("task", ERROR, e, what, claim, truth, self.values(spec.success, robot, t))

    def resumes(self) -> None:
        for e in self.actions("RESUME"):
            spec, robot, t = self.plans.step(e["task_run"], e["step"]), e["robot"], ticks(e["t"])
            what = f"{e['task_run']} 단계 {e['step']} {spec.skill.name}"
            if self.all_hold(spec.pre, robot, t):
                self.add("resume", OK, e, what, f"{e['rule']} 시작 조건 참", "시작 조건 참")
            else:
                self.add("resume", ERROR, e, what, f"{e['rule']} 시작 조건 참", "시작 조건 거짓", self.values(spec.pre, robot, t))

    def operator(self) -> None:
        for e in self.actions("OPERATOR_CONFIRMED"):
            robot, t = e["robot"], ticks(e["t"])
            goal = self.plans.goal(e["task_run"], e.get("step"), e["goal_kind"])
            where = f"단계 {e['step']}" if e.get("step") else "작업"
            what, claim = f"{e['ticket']} {e['task_run']} {where}", f"{e['rule']} 목표 상태 참"
            stated = self.tickets.get(e["ticket"], {}).get("goal")
            if stated is not None and stated != [dict(p) for p in goal]:
                self.add("operator", ERROR, e, what, claim, "티켓의 목표 상태가 카탈로그의 조건과 다름",
                         ", ".join(predicate_text(p) for p in stated))
            elif self.all_hold(goal, robot, t):
                self.add("operator", OK, e, what, claim, "목표 상태 참")
            else:
                self.add("operator", ERROR, e, what, claim, "목표 상태 거짓", self.values(goal, robot, t))

    def escalations(self) -> None:
        """A9 and O3 claim only that a condition was not observed true; if it was in fact true, the
        escalation was a justified unknown, never a wrong call."""
        for ticket in self.tickets.values():
            rule = ticket["verdict"].split()[0]
            if rule not in ("G1", "O3"):
                continue  # A3, A4, A6 and A7 tickets follow from verdicts checked above
            robot, t = ticket["robot"], ticks(ticket["t"])
            goal = self.plans.goal(ticket["task_run"], ticket["step"], ticket["goal_kind"])
            what, claim = f"{ticket['ticket']} {ticket['task_run']}", f"{ticket['verdict']}: 참으로 확인되지 않음"
            if self.all_hold(goal, robot, t):
                self.add("escalation", ABSTAINED, ticket, what, claim, "실제로는 참", self.values(goal, robot, t))
            else:
                self.add("escalation", OK, ticket, what, claim, "실제로 거짓", self.values(goal, robot, t))

    # --- what was executed ------------------------------------------------------------

    def executions(self) -> None:
        """A step the orchestrator has executed again must not have had its result already. Operator
        teleoperation counts as an earlier execution (step tickets only) but is not itself scored."""
        commands = {e["cmd_id"]: e for e in self.events if e["kind"] == "CMD" and e.get("purpose") == "step"}
        received = Counter(r["cmd_id"] for r in self.truth if r["kind"] == "CMD_RECEIVED")
        for cmd_id, count in sorted(received.items()):
            if count > 1:
                self.add("execution", ERROR, None, cmd_id, "한 번만 실행", f"실행기가 {count}번 실행")
        runs: dict[tuple[str, str, int], list[tuple[int, str, dict[str, Any] | None]]] = {}
        started: dict[str, int] = {}
        for r in self.truth:
            if r["kind"] == "CMD_RECEIVED" and r["accepted"] and r["cmd_id"] in commands:
                cmd = commands[r["cmd_id"]]
                runs.setdefault((r["robot"], cmd["task_run"], cmd["step"]), []).append((tick(r), r["cmd_id"], r))
            elif r["kind"] == "OPERATOR" and r["phase"] == "teleop_start":
                started[r["ticket"]] = tick(r)
            elif r["kind"] == "OPERATOR" and r["phase"] == "teleop_end" and r["status"] == "DONE":
                ticket = self.tickets.get(r["ticket"])
                if ticket is not None and ticket["goal_kind"] == STEP_POST:
                    key = (r["robot"], ticket["task_run"], ticket["step"])
                    runs.setdefault(key, []).append((started[r["ticket"]], f"조작자 {r['ticket']}", None))
        reruns = 0
        for (robot, task_run, index), items in sorted(runs.items()):
            spec = self.plans.step(task_run, index)
            items.sort(key=lambda item: (item[0], item[1]))
            for (_, earlier, _), (t, label, record) in zip(items, items[1:]):
                if record is None:
                    continue  # the operator's own decision
                reruns += 1
                what = f"{task_run} 단계 {index} {spec.skill.name} {label}"
                if self.all_hold(spec.post, robot, t, before=True):
                    self.add("execution", ERROR, record, what, "재실행", "직전에 작업 후 상태가 이미 참 (중복 실행)",
                             f"앞선 실행 {earlier}가 결과를 냄: {self.values(spec.post, robot, t - 1)}")
                else:
                    self.add("execution", OK, record, what, "재실행", "직전에 작업 후 상태 거짓",
                             f"앞선 실행 {earlier}가 결과를 내지 못함")
        if not reruns and not self.errors_in("execution"):
            self.add("execution", OK, None, "모든 단계", "한 번씩 실행", f"실행 {sum(len(v) for v in runs.values())}개, 재실행 없음")

    def errors_in(self, check: str) -> list[Finding]:
        return [f for f in self.findings if f.check == check and f.result == ERROR]

    def link_downs(self) -> None:
        for e in self.events:
            if e["kind"] != "LINK" or e["state"] != "DOWN":
                continue
            t, last = ticks(e["t"]), ticks(e["last_rx"])
            spans = self.links.down_spans("robot", e["robot"])
            what, claim = f"{e['robot']} 링크", f"DOWN (마지막 하트비트 {e['last_rx']}초)"
            if any(start <= t and end > last for start, end in spans):
                self.add("link", OK, e, what, claim, "그 구간에 실제로 끊김")
            else:
                self.add("link", ERROR, e, what, claim, "그 구간에 끊긴 적 없음 (잘못된 DOWN)")

    # --- rules that hold whatever the scenario ---------------------------------------

    def rules(self) -> None:
        before = len(self.errors_in("rules"))
        for robot in self.site.robots:
            held = teleop = None
            for e in self.events:
                if e["robot"] != robot:
                    continue
                if e["kind"] == "LINK":
                    held = e if e["state"] == "DOWN" else None
                elif e["kind"] == "OPERATOR" and e["status"] == "ASSIGNED":
                    teleop = e
                elif e["kind"] == "ACTION" and e["rule"] in ("O2", "O3", "O4"):
                    teleop = None
                elif e["kind"] in ("CMD", "QUERY") and held is not None:
                    self.add("rules", ERROR, e, f"{e['kind']} {e['cmd_id']}", "보내지 않음", f"링크 DOWN({held['t']}초) 중에 보냄")
                elif e["kind"] == "CMD" and teleop is not None:
                    self.add("rules", ERROR, e, f"CMD {e['cmd_id']}", "보내지 않음",
                             f"{teleop['ticket']} 원격 조작·확인({teleop['t']}초~) 중에 보냄")
        active = None
        for e in self.events:
            if e["kind"] == "OPERATOR" and e["status"] == "ASSIGNED":
                if active is not None:
                    self.add("rules", ERROR, e, e["ticket"], "조작자는 한 번에 티켓 하나", f"{active} 진행 중에 배정")
                active = e["ticket"]
            elif e["kind"] == "OPERATOR" and e["status"] in ("DONE", "UNABLE") and e["ticket"] == active:
                active = None
        teleop_start: dict[str, int] = {}
        for r in self.truth:
            if r["kind"] == "OPERATOR" and r["phase"] in ("teleop_start", "teleop_end"):
                teleop_start[r["robot"]] = tick(r) if r["phase"] == "teleop_start" else None
            elif r["kind"] == "CMD_RECEIVED" and teleop_start.get(r["robot"]) is not None:
                self.add("rules", ERROR, r, f"CMD_RECEIVED {r['cmd_id']}", "원격 조작 중 로봇 명령 없음", "원격 조작 중에 로봇이 받음")
        if len(self.errors_in("rules")) == before:
            self.add("rules", OK, None, "모든 로봇", "링크 DOWN·원격 조작 중 명령 없음, 조작자 티켓 하나씩", "위반 없음")

    def blind(self) -> None:
        """The orchestrator's log names no fault, fault field or scenario (R7)."""
        faults = [f["fault"] for f in next(r for r in self.truth if r["kind"] == "INIT")["faults"]]
        before = len(self.errors_in("blind"))
        for e in self.events:
            keys = sorted(FAULT_KEYS & set(e))
            line = dumps(e)
            leaked = [name for name in faults + self.names if name in line]
            if keys or leaked:
                self.add("blind", ERROR, e, f"{e['kind']} 이벤트", "장애 정보 없음", "장애 정보가 있음",
                         ", ".join([f"필드 {k}" for k in keys] + [f"이름 {n}" for n in leaked]))
        if len(self.errors_in("blind")) == before:
            self.add("blind", OK, None, "events.jsonl", "장애 정보 없음",
                     f"장애 {len(faults)}개의 ID·필드와 시나리오 이름이 없음")

    def final(self) -> None:
        final = self.world.final or {}
        for e in self.actions("TASK_DONE"):
            spec, robot = self.plans.task(e["task_run"]), e["robot"]
            unmet = [predicate_text(p) for p in spec.success if not holds_in(final, p, robot)]
            if unmet:
                self.add("final", ERROR, e, f"{e['task_run']} 작업", "완료", "FINAL 세계에서 성공 조건 거짓", ", ".join(unmet))
            else:
                self.add("final", OK, e, f"{e['task_run']} 작업", "완료", "FINAL 세계에서 성공 조건 참")

    def freshness(self) -> None:
        """Evidence behind a verdict, a resume check or an operator check was sampled at or after its since."""
        checked, before = 0, len(self.errors_in("freshness"))
        for e in self.events:
            if e["kind"] == "VERDICT":
                items = e["evidence"] + e.get("pre", [])
            elif e["kind"] == "ACTION" and e.get("since") is not None:
                items = e.get("evidence") or []
            else:
                continue
            for item in items:
                for reading in item["readings"]:
                    checked += 1
                    if ticks(reading["t"]) < ticks(e["since"]):
                        self.add("freshness", ERROR, e, f"{e['kind']} {e.get('task_run')}", f"since {e['since']}초 이후 관측",
                                 f"{reading['sensor']} {reading['t']}초 관측을 씀", item["check"])
        if len(self.errors_in("freshness")) == before:
            self.add("freshness", OK, None, "판정·재개·조작자 확인", "since 이후 관측만", f"근거 관측 {checked}개 모두 since 이후")


def rules_seen(events: list[dict[str, Any]]) -> Counter:
    """How often each rule ID appears. Verdict rules (V, T, G) count VERDICT events, other rules count
    ACTION and OPERATOR events; fleet decisions in DISPATCH rows (K, H, R) count as present only."""
    seen: Counter = Counter()
    for e in events:
        rule = e.get("rule")
        if e["kind"] == "VERDICT" or (e["kind"] in ("ACTION", "OPERATOR") and rule and rule[0] not in "VTG"):
            seen[rule] += 1
        elif e["kind"] == "DISPATCH":
            for row in e["fleet"]:
                seen.setdefault(row["rule"], 0)
    return seen


def expectations(events: list[dict[str, Any]], expect: dict[str, Any] | None) -> list[Expectation]:
    """The scenario's [expect] table against the orchestrator's log (only the audit reads it)."""
    if not expect:
        return []
    seen = rules_seen(events)
    items = []
    if "tasks_done" in expect:
        done = sum(1 for e in events if e["kind"] == "ACTION" and e["action"] == "TASK_DONE")
        items.append(Expectation("완료한 작업 수", expect["tasks_done"], done))
    if "tickets" in expect:
        opened = [f"{e['robot']} {e['priority']}" for e in events if e["kind"] == "TICKET"]
        items.append(Expectation("티켓 (로봇 우선순위, 열린 순)", list(expect["tickets"]), opened))
    if "rules" in expect:
        items.append(Expectation("나와야 할 규칙", list(expect["rules"]), [r for r in expect["rules"] if r in seen]))
    if "absent" in expect:
        items.append(Expectation("나오면 안 되는 규칙", [], [r for r in expect["absent"] if r in seen]))
    for rule, count in sorted(expect.get("counts", {}).items()):
        items.append(Expectation(f"{rule} 횟수", count, seen.get(rule, 0)))
    return items
