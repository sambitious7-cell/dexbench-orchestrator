"""Audit results: one finding per checked claim, and the scenario's expectations."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from fleet.jsonlog import canonical

OK, ABSTAINED, ERROR = "OK", "ABSTAINED", "ERROR"  # correct · justified unknown · wrong
RESULT_TEXT = {OK: "맞음", ABSTAINED: "정당한 모름", ERROR: "틀림"}

CHECKS = {
    "replay": "실제 상태 재구성",
    "verdict": "단계 판정",
    "task": "작업 판정",
    "decision": "후속 조치",
    "resume": "재개 확인 A8",
    "operator": "조작자 뒤 확인 O2",
    "escalation": "확인 실패 이관",
    "execution": "재실행",
    "link": "링크 판정",
    "rules": "규칙",
    "blind": "판단 입력",
    "final": "최종 상태",
    "since": "기준 시각",
    "freshness": "증거 신선도",
    "evidence": "증거 관측값",
}


@dataclass(frozen=True)
class Finding:
    check: str  # a key of CHECKS
    result: str  # OK, ABSTAINED or ERROR
    t: float | None
    robot: str | None
    what: str  # what was claimed about, e.g. "MF-2#1 5/6 fasten.torque"
    claim: str  # what the orchestrator said
    truth: str  # what the hidden state was
    why: str = ""


@dataclass(frozen=True)
class Expectation:
    item: str
    expected: Any
    actual: Any

    @property
    def ok(self) -> bool:
        return self.expected == self.actual


@dataclass
class AuditReport:
    scenario: str
    findings: list[Finding]
    expectations: list[Expectation] = field(default_factory=list)

    @property
    def errors(self) -> list[Finding]:
        return [f for f in self.findings if f.result == ERROR]

    @property
    def passed(self) -> bool:
        return not self.errors

    @property
    def expected(self) -> bool | None:
        """None when the scenario states no expectations."""
        return all(e.ok for e in self.expectations) if self.expectations else None

    def of(self, check: str, result: str | None = None) -> list[Finding]:
        return [f for f in self.findings if f.check == check and (result is None or f.result == result)]

    def counts(self) -> dict[str, dict[str, int]]:
        table = {check: {OK: 0, ABSTAINED: 0, ERROR: 0} for check in CHECKS}
        for f in self.findings:
            table[f.check][f.result] += 1
        return {check: row for check, row in table.items() if any(row.values())}

    def to_dict(self) -> dict[str, Any]:
        return {
            "scenario": self.scenario,
            "passed": self.passed,
            "expected": self.expected,
            "counts": self.counts(),
            "findings": [asdict(f) for f in self.findings],
            "expectations": [{"item": e.item, "expected": e.expected, "actual": e.actual, "ok": e.ok}
                             for e in self.expectations],
        }


def write_report(report: AuditReport, path: Path | str) -> None:
    """audit.json: byte-identical for the same logs on any machine (fleet/jsonlog.py rules)."""
    text = json.dumps(canonical(report.to_dict()), ensure_ascii=False, indent=1, allow_nan=False)
    Path(path).write_text(text + "\n", encoding="utf-8", newline="\n")


def summary_line(report: AuditReport) -> str:
    judged = report.of("verdict") + report.of("task")
    right = sum(f.result != ERROR for f in judged)
    unknown = sum(f.result == ABSTAINED for f in judged)
    reruns = [f for f in report.of("execution") if f.claim == "재실행"]
    expected = {True: "기대 결과 일치", False: "기대 결과와 다름", None: "기대 결과 없음"}[report.expected]
    verdicts = f"판정 {len(judged)}개 모두 맞음" if right == len(judged) else f"판정 {len(judged)}개 중 맞음 {right}"
    verdicts += f" (그중 정당한 모름 {unknown})" if unknown else ""
    return (f"사후 검증 {'통과' if report.passed else '실패'} (틀린 항목 {len(report.errors)}): {verdicts} · "
            f"재개 확인 {len(report.of('resume'))} · 조작자 확인 {len(report.of('operator'))} · 재실행 {len(reruns)} · {expected}")


def report_lines(report: AuditReport, everything: bool = False) -> list[str]:
    """The summary, then every finding that is not plainly correct (all of them with `everything`)."""
    lines = [summary_line(report)]
    for f in report.findings:
        if not everything and f.result == OK:
            continue
        when = f"t={f.t:7.1f}  {f.robot or '--':<2}" if f.t is not None else " " * 13
        why = f". {f.why}" if f.why else ""
        lines.append(f"  {RESULT_TEXT[f.result]}  {when}  [{CHECKS[f.check]}] {f.what}: {f.claim} → 실제 {f.truth}{why}")
    for e in report.expectations:
        if everything or not e.ok:
            lines.append(f"  {'기대 일치' if e.ok else '기대와 다름'}  {e.item}: 기대 {e.expected}, 실제 {e.actual}")
    return lines
