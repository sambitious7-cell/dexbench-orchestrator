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
from fleet.protocol import seconds, ticks
from fleet.site import Site

from . import rules
from .clock import Baselines, claims
from .hidden import NEVER, HiddenWorld, Links, holds_in, occlusions, tick
from .observe import Observer, classify, explain, sensor_kind, supported
from .plan import STEP_POST, TASK_SUCCESS, Plans
from .report import ABSTAINED, ERROR, OK, AuditReport, Expectation, Finding

TRUTH_TEXT = {"T": "참", "F": "거짓", "U": "모름"}

# Fault and scenario fields that must never reach the orchestrator's log (docs/decisions.md D-24)
FAULT_KEYS = frozenset({"fault", "faults", "nth", "robot_reason", "apply", "set", "seed", "effect", "trigger",
                        "occlude", "occlusion", "link_cut", "after_s", "down_s", "until", "subjects", "hidden"})


def audit(events: list[dict[str, Any]], truth: list[dict[str, Any]], catalog: Catalog, site: Site,
          names: Sequence[str] = (), expect: dict[str, Any] | None = None) -> AuditReport:
    """Score one run. `names` are the scenario's names, which must not appear in the orchestrator's log."""
    auditor = _Auditor(events, truth, catalog, site, names)
    for check in (auditor.replay, auditor.verdicts, auditor.decisions, auditor.resumes, auditor.operator,
                  auditor.escalations, auditor.executions, auditor.link_timing, auditor.baselines, auditor.rules, auditor.blind,
                  auditor.final, auditor.freshness, auditor.evidence):
        check()
    return AuditReport(names[0] if names else "", auditor.findings, expectations(events, expect))


class _Auditor:
    def __init__(self, events, truth, catalog: Catalog, site: Site, names: Sequence[str]):
        self.events, self.truth = events, truth
        self.site, self.names = site, [n for n in names if n]
        self.world = HiddenWorld(truth)
        self.links = Links(truth)
        self.observer = Observer(catalog, site, self.world, occlusions(truth), self.links)
        self.clock = Baselines(events, truth, site, self.links)
        self.plans = Plans(catalog)
        self.tickets = {e["ticket"]: e for e in events if e["kind"] == "TICKET"}
        self.responses = {r["cmd_id"]: r["status"] for r in truth if r["kind"] == "CMD_DONE"}  # the robot's final
        self.step_commands: dict[tuple[str, str, int], list[dict[str, Any]]] = {}  # first send of each cmd_id
        for e in events:
            if e["kind"] == "CMD" and e.get("purpose") == "step":
                sent = self.step_commands.setdefault((e["robot"], e["task_run"], e["step"]), [])
                if all(c["cmd_id"] != e["cmd_id"] for c in sent):
                    sent.append(e)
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
        claim = f"{e['rule']} {e['verdict']} ({e['outcome']}), 응답 {e['response']}"
        table = self.rule_problems(e)
        if table:
            self.add("verdict", ERROR, e, what, claim, truth, table)
            return
        if e["outcome"] != rules.UNCLEAR:
            if e["outcome"] == truth:
                self.add("verdict", OK, e, what, claim, truth)
            else:
                self.add("verdict", ERROR, e, what, claim, truth, self.values(spec.post + spec.pre, robot, t))
            return
        kinds = self.kinds(robot, spec.skill.evidence)
        logged = self.logged_readings(e["evidence"] + e.get("pre", []))
        ideal_post, why_post = self.observer.ideal(spec.post, robot, kinds, since, t, logged)
        ideal_pre, why_pre = self.observer.ideal(spec.pre, robot, kinds, since, t, logged)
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
        rule = e["rule"]
        if rule not in rules.TASK_RULES or e["verdict"] != rules.NAMES[rule]:
            self.add("task", ERROR, e, what, claim, truth,
                     "작업 판정표에 없는 규칙이나 이름: T1 TASK_SUCCESS, T2 TASK_NOT_MET, T3 TASK_UNVERIFIED")
        elif rule == "T3":
            logged = self.logged_readings(e["evidence"])
            seen, why = self.observer.ideal(spec.success, robot, self.kinds(robot), since, t, logged)
            ideal = {"T": "성공 조건 참", "F": "성공 조건 거짓"}.get(seen, "모름")
            if seen == "U":
                self.add("task", ABSTAINED, e, what, claim, truth, explain(why))
            else:
                self.add("task", ERROR, e, what, claim, truth, f"그 시각 관측으로 판정할 수 있었음 (이상적인 관측자: {ideal}): {self.values(spec.success, robot, t)}")
        elif (rule == "T1") == met:
            self.add("task", OK, e, what, claim, truth)
        else:
            self.add("task", ERROR, e, what, claim, truth, self.values(spec.success, robot, t))

    def rule_problems(self, e: dict[str, Any]) -> str:
        """'' when a step verdict names the robot's real final response and follows the verdict table."""
        problems = []
        sent = self.responses.get(e["cmd_id"])
        if sent != e["response"]:
            problems.append(f"로봇이 보낸 최종 응답은 {sent or '없음'}")
        expected = rules.VERDICTS.get((e["response"], e["outcome"]))
        if e["rule"] != expected:
            problems.append(f"응답 {e['response']} × 결과 {e['outcome']}는 판정표로 {expected} {rules.NAMES.get(expected, '')}")
        elif e["verdict"] != rules.NAMES[expected]:
            problems.append(f"{expected}의 이름은 {rules.NAMES[expected]}")
        return "; ".join(problems)

    def logged_readings(self, items: Sequence[dict[str, Any]]) -> dict[tuple[str, str], tuple[Any, float]]:
        """Readings in the evidence that agree with the hidden state, with their sensor's error."""
        found = {}
        for item in items:
            for r in item["readings"]:
                if not self.observer.consistent(r):
                    found[(r["subject"], r["field"])] = (r["value"], self.observer.error_of(sensor_kind(r["sensor"]), r["field"]))
        return found

    def decisions(self) -> None:
        """The action after each verdict follows the audit's own action table, with the attempt
        number counted from the commands sent and the retry budget from the catalog (D-45)."""
        for robot in self.site.robots:
            mine = [e for e in self.events if e["robot"] == robot]
            for i, e in enumerate(mine):
                if e["kind"] == "VERDICT":
                    self.decision(e, mine[i + 1:])

    def decision(self, e: dict[str, Any], later: list[dict[str, Any]]) -> None:
        problems = []
        if e["scope"] == "step":
            spec = self.plans.step(e["task_run"], e["step"])
            sent = [c for c in self.step_commands.get((e["robot"], e["task_run"], e["step"]), ()) if c["seq"] < e["seq"]]
            attempt = next((n for n, c in enumerate(sent, 1) if c["cmd_id"] == e["cmd_id"]), 0)
            budget = 1 + spec.skill.retry_max
            rule, names, priority = rules.step_decision(e["outcome"], spec.skill.rerun, budget - attempt)
            what = f"{e['task_run']} {e['step']}/{e['of']} {spec.skill.name} 시도 {attempt}/{budget}"
            basis = f"{e['outcome']} · {spec.skill.rerun} · 남은 재시도 {budget - attempt}"
            if e.get("attempt") != attempt:
                problems.append(f"시도 번호를 {e.get('attempt')}로 기록, 보낸 명령으로는 {attempt}")
        else:
            rule, names, priority = rules.task_decision(e["rule"])
            what, basis, spec, attempt = f"{e['task_run']} 작업", e["rule"], None, 0
        expected = f"{rule} {'/'.join(names)}" + (f" {priority}" if priority else "")
        action = next((x for x in later if x["kind"] == "ACTION"), None)
        if action is None:
            self.add("decision", ERROR, e, what, "조치 없음", expected, basis)
            return
        after = later[later.index(action) + 1:]
        ticket = after[0] if after and after[0]["kind"] == "TICKET" else None
        claim = f"{action['rule']} {action['action']}" + (f" {ticket['priority']}" if ticket else "")
        if action["rule"] != rule or action["action"] not in names:
            problems.append(f"조치표로는 {expected}")
        if priority is not None and (ticket is None or ticket["priority"] != priority):
            problems.append(f"티켓 우선순위는 {priority}여야 함")
        if action["action"] == "RETRY":
            problems += self.retry_problems(e, action, spec, attempt)
        self.add("decision", ERROR if problems else OK, e, what, claim, expected, "; ".join(problems) or basis)

    def retry_problems(self, e: dict[str, Any], action: dict[str, Any], spec, attempt: int) -> list[str]:
        """The retry goes out as the next attempt, with a new cmd_id and the catalog's next variant."""
        sent = self.step_commands.get((e["robot"], e["task_run"], e["step"]), ())
        following = next((c for c in sent if c["seq"] > action["seq"]), None)
        variant = spec.skill.retry_variants[attempt - 1] if 0 < attempt <= len(spec.skill.retry_variants) else None
        if following is None:
            return ["재시도 명령을 보내지 않음"]
        if (following["attempt"], following["variant"]) != (attempt + 1, variant):
            return [f"재시도는 시도 {attempt + 1}, 변형 {variant}여야 함 (보낸 것: 시도 {following['attempt']}, "
                    f"변형 {following['variant']})"]
        return []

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

    def link_timing(self) -> None:
        """Heartbeat misses, DOWN and UP as the link rule gives them on the heartbeats the real link
        let through (fleet/audit/clock.py), against the orchestrator's HB_MISS and LINK events."""
        for robot in self.site.robots:
            expected = [{k: v for k, v in x.items() if k != "first"} for x in self.clock.supervision[robot] if not x.get("first")]
            logged = [link_record(e) for e in self.events if e["robot"] == robot and e["kind"] in ("HB_MISS", "LINK")
                      and not e.get("first")]
            if logged != expected:
                wrong = next((i for i, (a, b) in enumerate(zip(logged, expected)) if a != b), min(len(logged), len(expected)))
                self.add("link", ERROR, None, f"{robot} 링크", describe_link(logged[wrong:wrong + 1]) or "기록 없음",
                         describe_link(expected[wrong:wrong + 1]) or "기록 없어야 함",
                         f"{wrong + 1}번째 하트비트 누락·링크 기록부터 다름 (실제 단절과 하트비트 주기로 다시 계산한 것과 비교)")
                continue
            spans = self.links.down_spans("robot", robot)
            for down in (x for x in expected if x["kind"] == "DOWN"):
                up = next((x for x in expected if x["kind"] == "UP" and x["t"] > down["t"]), None)
                cut = next(((a, b) for a, b in spans if a <= down["t"] and b > down["last_rx"]), None)
                real = f"실제 단절 {seconds(cut[0])}~{seconds(cut[1]) if cut[1] < NEVER else '끝'}초" if cut else "실제 단절 없음"
                claim = f"DOWN {seconds(down['t'])}초 (마지막 수신 {seconds(down['last_rx'])}초)" + (
                    f" → UP {seconds(up['t'])}초 (하트비트 {seconds(up['sent'])}초)" if up else "")
                self.add("link", OK if cut else ERROR, None, f"{robot} 링크", claim,
                         real + ", 누락·DOWN·UP 시각이 하트비트 규칙으로 다시 계산한 것과 같음")

    def baselines(self) -> None:
        """Each claim's since is no earlier than the baseline recomputed from the truth record (D-54)."""
        before, counted, equal = len(self.errors_in("since")), 0, 0
        for e in claims(self.events):
            need, why = self.clock.required(e)
            logged = ticks(e["since"])
            counted += 1
            equal += logged == need
            if logged < need:
                where = f"{e['task_run']} 단계 {e['step']}" if e.get("step") else f"{e.get('task_run')} 작업"
                self.add("since", ERROR, e, f"{e['kind']} {e.get('action') or e.get('rule')} {where}",
                         f"since {e['since']}초", f"최소 {seconds(need)}초",
                         f"{why} 이후 관측만 근거가 될 수 있는데, 기록한 since가 더 일러 그 전 관측도 근거로 받아들임")
        if len(self.errors_in("since")) == before:
            self.add("since", OK, None, "판정·재개·시야 확보·조작자 확인", "기록한 since",
                     f"판단 {counted}개 모두 다시 계산한 최소 기준 시각 이상 (같음 {equal}개)")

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

    def claims(self):
        """(event, evidence items, conditions by their text, allowed sensor types) for every logged
        claim that carries evidence: verdicts, resume checks, clear views and operator checks."""
        def texts(preds):
            return {predicate_text(p): p for p in preds}

        for e in self.events:
            robot = e["robot"]
            if e["kind"] == "VERDICT" and e["scope"] == "step":
                spec = self.plans.step(e["task_run"], e["step"])
                yield e, e["evidence"] + e.get("pre", []), texts(spec.post + spec.pre), self.kinds(robot, spec.skill.evidence)
            elif e["kind"] == "VERDICT":
                yield e, e["evidence"], texts(self.plans.task(e["task_run"]).success), self.kinds(robot)
            elif e["kind"] == "ACTION" and e.get("evidence") and e.get("since") is not None:
                if e["action"] == "OPERATOR_CONFIRMED":
                    goal = self.plans.goal(e["task_run"], e.get("step"), e["goal_kind"])
                    evidence = None if e["goal_kind"] == TASK_SUCCESS else self.plans.step(e["task_run"], e["step"]).skill.evidence
                    yield e, e["evidence"], texts(goal), self.kinds(robot, evidence)
                elif e.get("step") is not None:
                    spec = self.plans.step(e["task_run"], e["step"])
                    yield e, e["evidence"], texts(spec.post + spec.pre), self.kinds(robot, spec.skill.evidence)

    def evidence(self) -> None:
        """Logged evidence agrees with the hidden state, and each item's result is what it supports (D-46)."""
        before, counted = len(self.errors_in("evidence")), Counter()
        for e, items, conditions, kinds in self.claims():
            robot, since, t = e["robot"], ticks(e["since"]), ticks(e["t"])
            for item in items:
                pred = conditions.get(item["check"])
                problems = [why for r in item["readings"] if (why := self.observer.consistent(r))]
                counted["items"] += 1
                counted["readings"] += len(item["readings"])
                result, cause = item["result"], item.get("cause", "")
                if pred is None:
                    problems.append("이 단계·작업의 조건에 없는 항목")
                elif result in ("TRUE", "FALSE") or (result == "UNKNOWN" and cause == "error"):
                    logged = {(r["subject"], r["field"]): (r["value"], self.observer.error_of(sensor_kind(r["sensor"]), r["field"]))
                              for r in item["readings"]}
                    if not {(ref.subject, ref.field) for ref in reads(pred, robot)} <= set(logged):
                        problems.append("판단에 쓴 관측값이 빠짐")
                    elif (shown := supported(pred, robot, logged)) != result[0]:
                        problems.append(f"관측값과 그 오차로는 {TRUTH_TEXT[shown]}인데 {TRUTH_TEXT[result[0]]}으로 기록")
                elif result == "UNKNOWN" and cause == "hidden":
                    counted["hidden"] += 1
                    if why := self.observer.hidden_claim(pred, robot, kinds, since, t):
                        problems.append(f"가려졌다고 기록했지만 {why}")
                elif result == "UNKNOWN" and cause == "no_sensor" and (why := self.observer.no_sensor_claim(pred, robot, kinds)):
                    problems.append(f"허용 센서가 없다고 기록했지만 {why}")
                if problems:
                    self.add("evidence", ERROR, e, f"{e['kind']} {e.get('task_run')} {item['check']}",
                             f"{item['result']}" + (f" ({cause})" if cause else ""), "근거가 맞지 않음", "; ".join(problems))
        if len(self.errors_in("evidence")) == before:
            self.add("evidence", OK, None, "판정·재개·시야 확보·조작자 확인", "근거 관측이 실제 상태와 맞음",
                     f"항목 {counted['items']}개, 관측값 {counted['readings']}개가 그 시각 실제 상태와 센서 오차 안에서 같고 "
                     f"각 항목의 참·거짓·모름을 뒷받침함"
                     + (f", 가림 주장 {counted['hidden']}개 모두 실제 가림" if counted["hidden"] else ""))


def link_record(e: dict[str, Any]) -> dict[str, Any]:
    """An HB_MISS or LINK event in the form fleet/audit/clock.py gives, in ticks."""
    if e["kind"] == "HB_MISS":
        return {"kind": "MISS", "t": ticks(e["t"]), "missed": e["missed"], "due": ticks(e["due"]), "last_rx": ticks(e["last_rx"])}
    if e["state"] == "DOWN":
        return {"kind": "DOWN", "t": ticks(e["t"]), "missed": e["missed"], "last_rx": ticks(e["last_rx"])}
    silent = e.get("silent_since")
    return {"kind": "UP", "t": ticks(e["t"]), "sent": ticks(e["sent"]), "last_rx": ticks(silent) if silent is not None else None}


def describe_link(items: list[dict[str, Any]]) -> str:
    texts = []
    for x in items:
        if x["kind"] == "MISS":
            texts.append(f"누락 {x['missed']} {seconds(x['t'])}초 (마지막 수신 {seconds(x['last_rx'])}초)")
        elif x["kind"] == "DOWN":
            texts.append(f"DOWN {seconds(x['t'])}초 (마지막 수신 {seconds(x['last_rx'])}초)")
        else:
            texts.append(f"UP {seconds(x['t'])}초 (하트비트 {seconds(x['sent'])}초)")
    return ", ".join(texts)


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
