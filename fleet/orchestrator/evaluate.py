"""Evaluating state predicates against the belief: true, false, unknown, or not yet.

A predicate is TRUE or FALSE only when every field it reads has a reading taken at
or after `since` (usually the tick the robot sent its response) by a sensor the
caller allows. Otherwise it is WAITING (nothing fresh yet) or UNKNOWN (a sensor
looked but the subject was hidden, or no allowed sensor can report the field).
Keeping UNKNOWN apart from FALSE is what stops a missing observation from being
treated as a failure.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from enum import Enum
from typing import Any

from fleet.catalog import Predicate, SensorType
from fleet.catalog.predicates import FieldRef, hold_ticks, holds, reads
from fleet.catalog.report import predicate_text
from fleet.protocol import seconds

from .belief import OCCLUDED, WAITING, Belief, Reading


class Truth(str, Enum):
    TRUE = "TRUE"
    FALSE = "FALSE"
    UNKNOWN = "UNKNOWN"
    WAITING = "WAITING"


@dataclass(frozen=True)
class Check:
    text: str
    truth: Truth
    readings: tuple[dict[str, Any], ...] = ()
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        record: dict[str, Any] = {"check": self.text, "result": self.truth.value, "readings": list(self.readings)}
        if self.note:
            record["note"] = self.note
        return record


def check(
    pred: Predicate,
    robot: str,
    belief: Belief,
    kinds: Collection[str],
    since: int,
    sensors: dict[str, SensorType],
) -> Check:
    text = predicate_text(pred)
    found: dict[FieldRef, Reading] = {}
    for ref in reads(pred, robot):
        usable = [k for k in kinds if ref.field in sensors[k].fields and ref.source in (None, k)]
        if not usable:
            return Check(text, Truth.UNKNOWN, note=f"no allowed sensor reports {ref.subject}.{ref.field}")
        result = belief.lookup(ref.subject, ref.field, usable, since)
        if result == OCCLUDED:
            return Check(text, Truth.UNKNOWN, note=f"{ref.subject} hidden from {', '.join(usable)}")
        if result == WAITING:
            return Check(text, Truth.WAITING, note=f"no observation of {ref.subject}.{ref.field} yet")
        found[ref] = result

    readings = tuple(_describe(ref, r) for ref, r in found.items())
    if not holds(pred, robot, lambda ref: found[ref].value):
        return Check(text, Truth.FALSE, readings)
    need = hold_ticks(pred)
    if need:
        held = min(r.tick - max(r.since, since) for r in found.values())
        if held < need:
            return Check(text, Truth.WAITING, readings, f"held {seconds(held)} of {seconds(need)} s")
    return Check(text, Truth.TRUE, readings)


def check_all(predicates: list[Predicate], robot: str, belief: Belief, kinds: Collection[str], since: int,
              sensors: dict[str, SensorType]) -> list[Check]:
    return [check(p, robot, belief, kinds, since, sensors) for p in predicates]


def combine(checks: list[Check]) -> Truth:
    """FALSE if any check is false; TRUE if all are true; otherwise WAITING or UNKNOWN."""
    truths = {c.truth for c in checks}
    if Truth.FALSE in truths:
        return Truth.FALSE
    if truths <= {Truth.TRUE}:
        return Truth.TRUE
    if Truth.WAITING in truths:
        return Truth.WAITING
    return Truth.UNKNOWN


def _describe(ref: FieldRef, reading: Reading) -> dict[str, Any]:
    return {
        "subject": ref.subject,
        "field": ref.field,
        "value": reading.value,
        "sensor": reading.sensor,
        "t": seconds(reading.tick),
    }
