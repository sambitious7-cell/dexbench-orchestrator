"""The rule tables, recomputed by the audit (docs/stage-3.md §1, docs/decisions.md D-45).

The audit keeps its own copy of the verdict table (response × outcome → V1..V7), the
task verdicts (T1..T3) and the action table (outcome × rerun policy × retries left →
A1..A7), instead of importing fleet.orchestrator.verifier. A rule in the orchestrator's
log that does not follow the table is then caught even when the outcome is right.
tests/test_audit.py checks that the two copies agree cell by cell.
"""

from __future__ import annotations

SUCCEEDED, FAILED = "SUCCEEDED", "FAILED"
DONE, RETRYABLE, CHANGED, UNCLEAR = "DONE", "RETRYABLE", "CHANGED", "UNCLEAR"

VERDICTS = {
    (SUCCEEDED, DONE): "V1", (SUCCEEDED, RETRYABLE): "V2", (SUCCEEDED, CHANGED): "V2", (SUCCEEDED, UNCLEAR): "V7",
    (FAILED, DONE): "V3", (FAILED, RETRYABLE): "V4", (FAILED, CHANGED): "V5", (FAILED, UNCLEAR): "V6",
}
NAMES = {
    "V1": "CONFIRMED_SUCCESS", "V2": "SUCCESS_NOT_OBSERVED", "V3": "FAILURE_NOT_OBSERVED", "V4": "CONFIRMED_FAILURE",
    "V5": "STATE_CHANGED", "V6": "FAILURE_UNVERIFIED", "V7": "SUCCESS_UNVERIFIED",
    "T1": "TASK_SUCCESS", "T2": "TASK_NOT_MET", "T3": "TASK_UNVERIFIED",
}
TASK_RULES = ("T1", "T2", "T3")

# The ACTION event names that carry each kind of decision
PROCEED, RETRY, ESCALATE = ("NEXT_STEP", "VERIFY_TASK"), ("RETRY",), ("ESCALATE",)


def step_decision(outcome: str, rerun: str, retries_left: int) -> tuple[str, tuple[str, ...], str | None]:
    """(rule, action names allowed, ticket priority) after a step verdict."""
    if outcome == DONE:
        return "A1", PROCEED, None
    if outcome == RETRYABLE:
        return ("A2", RETRY, None) if retries_left > 0 else ("A3", ESCALATE, "P2")
    if outcome == CHANGED:
        return "A4", ESCALATE, "P1"
    if rerun == "SAFE" and retries_left > 0:
        return "A5", RETRY, None
    return "A6", ESCALATE, "P1"


def task_decision(rule: str) -> tuple[str, tuple[str, ...], str | None]:
    """(rule, action names allowed, ticket priority) after a task verdict."""
    return ("T1", ("TASK_DONE",), None) if rule == "T1" else ("A7", ESCALATE, "P1")
