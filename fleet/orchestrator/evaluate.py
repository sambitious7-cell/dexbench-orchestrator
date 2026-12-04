"""Evaluating state predicates against the belief: true, false, unknown, or not yet.

A predicate is TRUE or FALSE only when every field it reads has a reading taken at
or after `since` (usually the tick the robot sent its response) by a sensor the
caller allows. Otherwise it is WAITING (nothing fresh yet) or UNKNOWN (a sensor
looked but the subject was hidden, or no allowed sensor can report the field).
Keeping UNKNOWN apart from FALSE is what stops a missing observation from being
treated as a failure.

Measured quantities carry the sensor's measurement error (catalog/sensors.toml,
noise). For measure_in_range and pose_within a reading r with error n means the
true value lies in [r - n, r + n]: TRUE when the whole interval meets the bound,
FALSE when the whole interval misses it, UNKNOWN when it straddles the bound.
Only the orchestrator applies this; the executor's ground truth is exact.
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
    cause: str = ""  # why it is not TRUE/FALSE: hidden, error (measurement band), waiting, no_sensor

    def to_dict(self) -> dict[str, Any]:
        record: dict[str, Any] = {"check": self.text, "result": self.truth.value, "readings": list(self.readings)}
        if self.note:
            record["note"] = self.note
        if self.cause:
            record["cause"] = self.cause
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
            return Check(text, Truth.UNKNOWN, note=f"no allowed sensor reports {ref.subject}.{ref.field}", cause="no_sensor")
        result = belief.lookup(ref.subject, ref.field, usable, since)
        if result == OCCLUDED:
            return Check(text, Truth.UNKNOWN, note=f"{ref.subject} hidden from {', '.join(usable)}", cause="hidden")
        if result == WAITING:
            return Check(text, Truth.WAITING, note=f"no observation of {ref.subject}.{ref.field} yet", cause="waiting")
        found[ref] = result

    readings = tuple(_describe(ref, r) for ref, r in found.items())
    if pred["pred"] in ("measure_in_range", "pose_within"):
        truth, note = _with_error(pred, robot, found, sensors)
        if pred.get("negate") and truth is not Truth.UNKNOWN:
            truth = Truth.FALSE if truth is Truth.TRUE else Truth.TRUE
        return Check(text, truth, readings, note, "error" if truth is Truth.UNKNOWN else "")
    if not holds(pred, robot, lambda ref: found[ref].value):
        return Check(text, Truth.FALSE, readings)
    need = hold_ticks(pred)
    if need:
        held = min(r.tick - max(r.since, since) for r in found.values())
        if held < need:
            return Check(text, Truth.WAITING, readings, f"held {seconds(held)} of {seconds(need)} s", "waiting")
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


def _with_error(pred: Predicate, robot: str, found: dict[FieldRef, Reading],
                sensors: dict[str, SensorType]) -> tuple[Truth, str]:
    """Three-valued truth of measure_in_range or pose_within, before negate."""

    def interval(ref: FieldRef) -> tuple[float, float, float] | None:
        reading = found[ref]
        value = reading.value
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        error = sensors[reading.kind].noise.get(ref.field, 0)
        return round(value - error, 6), round(value + error, 6), error

    if pred["pred"] == "measure_in_range":
        [ref] = reads(pred, robot)
        bounds = interval(ref)
        if bounds is None:
            return Truth.FALSE, f"{ref.subject}.{ref.field} is not a number"
        low, high, error = bounds
        least, most = pred.get("min"), pred.get("max")
        if (least is None or low >= least) and (most is None or high <= most):
            return Truth.TRUE, ""
        if (least is not None and high < least) or (most is not None and low > most):
            return Truth.FALSE, ""
        edge = least if least is not None and low < least else most
        return Truth.UNKNOWN, f"{ref.subject}.{ref.field}={found[ref].value} is within ±{error} of the bound {edge}"

    place, *errors = reads(pred, robot)  # place, pose_error_mm, pose_error_deg
    if found[place].value != pred["target"]:
        return Truth.FALSE, ""
    straddling = []
    for ref, tolerance in zip(errors, (pred["tol_mm"], pred["tol_deg"])):
        bounds = interval(ref)
        if bounds is None:
            return Truth.FALSE, f"{ref.subject}.{ref.field} is not a number"
        low, high, error = bounds
        if low > tolerance:
            return Truth.FALSE, ""
        if high > tolerance:
            straddling.append(f"{ref.subject}.{ref.field}={found[ref].value} is within ±{error} of the tolerance {tolerance}")
    if straddling:
        return Truth.UNKNOWN, "; ".join(straddling)
    return Truth.TRUE, ""


def _describe(ref: FieldRef, reading: Reading) -> dict[str, Any]:
    return {
        "subject": ref.subject,
        "field": ref.field,
        "value": reading.value,
        "sensor": reading.sensor,
        "t": seconds(reading.tick),
    }
