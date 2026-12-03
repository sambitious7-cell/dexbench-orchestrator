"""What each state predicate reads and when it holds.

The executor checks predicates against its hidden world state; the orchestrator
checks them against observations. Both use these functions, so the two sides
cannot disagree about what a predicate means. Only the source of the values
differs.

A predicate reads fields of subjects. A subject is an object (drink_1), a place-like
target (bracket_1.S4, table_4), or a robot (RT). Fields:

    place            where an object is; "<robot>.hand" while held and not yet carried anywhere
    holding          what a robot holds; None when the hand is empty
    state            a named state (intact, seated, adhered, barcode_up, ...)
    pose_error_mm,   pose error of an object relative to the place it is at
    pose_error_deg
    moving           whether an object is moving
    <quantity>       a measured quantity named by measure_in_range (torque_nm, coverage_pct, ...)
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from .model import Predicate

TICK_S = 0.1  # virtual time step (docs/decisions.md D-11)


@dataclass(frozen=True)
class FieldRef:
    subject: str
    field: str
    source: str | None = None  # sensor type the value must come from, if the predicate names one


def reads(pred: Predicate, robot: str) -> list[FieldRef]:
    """Fields the predicate needs, in a fixed order."""
    name = pred["pred"]
    if name == "at":
        return [FieldRef(pred["object"], "place")]
    if name in ("in_hand", "hand_empty"):
        return [FieldRef(robot, "holding")]
    if name == "pose_within":
        obj = pred["object"]
        return [FieldRef(obj, "place"), FieldRef(obj, "pose_error_mm"), FieldRef(obj, "pose_error_deg")]
    if name == "stable":
        return [FieldRef(pred["object"], "moving")]
    if name == "measure_in_range":
        return [FieldRef(pred["target"], pred["quantity"], pred.get("source"))]
    if name == "state_is":
        return [FieldRef(pred["target"], "state")]
    raise ValueError(f"unknown predicate {name!r}")


def holds(pred: Predicate, robot: str, value: Callable[[FieldRef], Any]) -> bool:
    """Whether the predicate is true, given a value for every field in reads()."""
    name = pred["pred"]
    if name == "at":
        result = value(FieldRef(pred["object"], "place")) == pred["place"]
    elif name == "in_hand":
        result = value(FieldRef(robot, "holding")) == pred["object"]
    elif name == "hand_empty":
        result = value(FieldRef(robot, "holding")) is None
    elif name == "pose_within":
        obj = pred["object"]
        result = (
            value(FieldRef(obj, "place")) == pred["target"]
            and _number(value(FieldRef(obj, "pose_error_mm"))) <= pred["tol_mm"]
            and _number(value(FieldRef(obj, "pose_error_deg"))) <= pred["tol_deg"]
        )
    elif name == "stable":
        result = value(FieldRef(pred["object"], "moving")) is False
    elif name == "measure_in_range":
        measured = _number(value(FieldRef(pred["target"], pred["quantity"], pred.get("source"))))
        result = pred.get("min", float("-inf")) <= measured <= pred.get("max", float("inf"))
    elif name == "state_is":
        result = value(FieldRef(pred["target"], "state")) == pred["state"]
    else:
        raise ValueError(f"unknown predicate {name!r}")
    return result != bool(pred.get("negate", False))


def hold_ticks(pred: Predicate) -> int:
    """How long the read values must have stayed the same before the predicate counts."""
    if pred["pred"] == "stable":
        return round(pred["seconds"] / TICK_S)
    return 0


def _number(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return float("nan")  # comparisons with NaN are false, so a missing number never satisfies a range
    return value
