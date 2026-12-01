"""Binding of {placeholders}: task parameters into steps, step arguments into skills.

A value that is exactly "{name}" is replaced by the bound value with its type kept
(a number stays a number, a list stays a list). A placeholder inside longer text is
formatted into the text, with list items joined by ", ".
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from .model import Predicate, Task

_PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")


class UnboundPlaceholder(KeyError):
    def __init__(self, name: str):
        super().__init__(name)
        self.name = name


def placeholders(value: Any) -> set[str]:
    """Names of all placeholders in a value, searched recursively."""
    if isinstance(value, str):
        return set(_PLACEHOLDER.findall(value))
    if isinstance(value, Mapping):
        found: set[str] = set()
        for item in value.values():
            found |= placeholders(item)
        return found
    if isinstance(value, (list, tuple)):
        found = set()
        for item in value:
            found |= placeholders(item)
        return found
    return set()


def resolve(value: Any, scope: Mapping[str, Any]) -> Any:
    if isinstance(value, str):
        whole = _PLACEHOLDER.fullmatch(value)
        if whole:
            return _lookup(whole.group(1), scope)
        return _PLACEHOLDER.sub(lambda m: _as_text(_lookup(m.group(1), scope)), value)
    if isinstance(value, Mapping):
        return {key: resolve(item, scope) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [resolve(item, scope) for item in value]
    return value


def iterate_foreach(foreach: Mapping[str, Any] | None, scope: Mapping[str, Any]) -> list[dict[str, Any]]:
    """One scope extension per iteration; [{}] when there is no foreach."""
    if not foreach:
        return [{}]
    if len(foreach) != 1:
        raise ValueError("foreach takes exactly one variable")
    (var, spec), = foreach.items()
    values = resolve(spec, scope)
    if not isinstance(values, list):
        raise ValueError(f"foreach variable {var!r} must resolve to a list")
    return [{var: item} for item in values]


@dataclass(frozen=True)
class BoundStep:
    index: int  # 1-based position in the expanded plan
    skill: str
    args: dict[str, Any]


def expand_steps(task: Task) -> list[BoundStep]:
    """The task's skill sequence with foreach unrolled and every argument bound."""
    plan: list[BoundStep] = []
    for step in task.steps:
        for extension in iterate_foreach(step.foreach, task.params):
            args = resolve(step.args, {**task.params, **extension})
            plan.append(BoundStep(len(plan) + 1, step.skill, args))
    return plan


def expand_predicates(predicates: tuple[Predicate, ...] | list[Predicate], scope: Mapping[str, Any]) -> list[Predicate]:
    """Bind predicates against a scope, unrolling any foreach."""
    bound: list[Predicate] = []
    for predicate in predicates:
        body = {key: value for key, value in predicate.items() if key != "foreach"}
        for extension in iterate_foreach(predicate.get("foreach"), scope):
            bound.append(resolve(body, {**scope, **extension}))
    return bound


def render_instruction(task: Task) -> str:
    return resolve(task.instruction, task.params)


def _lookup(name: str, scope: Mapping[str, Any]) -> Any:
    if name not in scope:
        raise UnboundPlaceholder(name)
    return scope[name]


def _as_text(value: Any) -> str:
    if isinstance(value, (list, tuple)):
        return ", ".join(str(item) for item in value)
    return str(value)
