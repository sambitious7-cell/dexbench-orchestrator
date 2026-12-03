"""What a skill does to the world (docs/decisions.md D-10).

On success the executor makes the skill's post-condition true: each post predicate
is applied to the world in order. A measured quantity gets an in-spec value: the
middle of a two-sided range, or a value just inside a one-sided bound. Scenario
faults (stage 3 onward) override this with failures and partial results.
"""

from __future__ import annotations

from typing import Any

from fleet.catalog import Predicate, expand_predicates
from fleet.catalog.predicates import holds

from .world import World


class EffectError(Exception):
    """The post-condition cannot be made true from the current world state."""


def bind(predicates: tuple[Predicate, ...], args: dict[str, Any]) -> list[Predicate]:
    return expand_predicates(predicates, args)


def unmet(predicates: list[Predicate], robot: str, world: World) -> list[Predicate]:
    """Predicates that are false in the hidden world state."""
    return [p for p in predicates if not holds(p, robot, world.value)]


def apply(predicates: list[Predicate], robot: str, world: World) -> list[dict[str, Any]]:
    changes: list[dict[str, Any]] = []

    def put(subject: str, field: str, value: Any) -> None:
        change = world.set(subject, field, value)
        if change is not None:
            changes.append(change)

    for pred in predicates:
        name = pred["pred"]
        negate = bool(pred.get("negate", False))
        if name == "at" and not negate:
            put(pred["object"], "place", pred["place"])
        elif name == "at":
            if world.get(pred["object"], "place") == pred["place"]:
                if world.get(robot, "holding") != pred["object"]:
                    raise EffectError(f"cannot move {pred['object']} away from {pred['place']}: {robot} is not holding it")
                put(pred["object"], "place", f"{robot}.hand")
        elif name == "in_hand":
            held = world.get(robot, "holding")
            if held not in (None, pred["object"]):
                raise EffectError(f"{robot} already holds {held}")
            put(robot, "holding", pred["object"])
            put(pred["object"], "moving", True)
        elif name == "hand_empty":
            held = world.get(robot, "holding")
            if held is not None:
                put(robot, "holding", None)
                put(held, "moving", False)
        elif name == "pose_within":
            put(pred["object"], "place", pred["target"])
            put(pred["object"], "pose_error_mm", round(pred["tol_mm"] / 4, 3))
            put(pred["object"], "pose_error_deg", round(pred["tol_deg"] / 4, 3))
        elif name == "stable":
            put(pred["object"], "moving", False)
        elif name == "measure_in_range":
            put(pred["target"], pred["quantity"], in_spec_value(pred.get("min"), pred.get("max")))
        elif name == "state_is" and not negate:
            put(pred["target"], "state", pred["state"])
        else:
            raise EffectError(f"cannot apply {name} with negate={negate}")

    still_false = unmet(predicates, robot, world)
    if still_false:
        raise EffectError(f"post-condition still false after applying it: {still_false}")
    return changes


def in_spec_value(low: float | None, high: float | None) -> float | int:
    if low is not None and high is not None:
        if isinstance(low, int) and isinstance(high, int) and low == high:
            return low
        return round((low + high) / 2, 3)
    if low is not None:
        return round(low + max(1, abs(low) * 0.01), 3)
    if high is None:
        raise EffectError("a range needs min or max")
    if high == 0:
        return high
    return round(high / 2, 3)
