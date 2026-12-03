"""Data model of the catalog: DexBench Actions, skills, and task definitions."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

Predicate = dict[str, Any]


@dataclass(frozen=True)
class Action:
    code: str
    name: str
    definition: str


@dataclass(frozen=True)
class Skill:
    """An executor skill and what the orchestrator needs to know to judge it."""

    name: str
    kind: str
    action: str | None
    summary: str
    params: tuple[str, ...]
    pre: tuple[Predicate, ...]
    post: tuple[Predicate, ...]
    evidence: tuple[str, ...]
    rerun: str
    on_link_loss: str
    clear_view: str | None
    retry_max: int
    retry_variants: tuple[str, ...]
    nominal_s: float
    dexbench_skill: str | None = None


@dataclass(frozen=True)
class SensorType:
    """A kind of sensor: which fields it reports and how its data travels (catalog/sensors.toml)."""

    name: str
    path: str  # "cell" or "robot"
    period_s: float
    fields: tuple[str, ...]
    noise: dict[str, float]


@dataclass(frozen=True)
class Step:
    """One entry of a task's skill sequence, before parameters are bound."""

    skill: str
    args: dict[str, Any]
    foreach: dict[str, Any] | None = None


@dataclass(frozen=True)
class Task:
    id: str
    domain: str
    name: str
    world: bool
    instruction: str
    priority: int
    resources: tuple[str, ...]
    params: dict[str, Any]
    steps: tuple[Step, ...]
    success: tuple[Predicate, ...]
    source: str = ""  # path relative to the catalog root, used in messages


@dataclass(frozen=True)
class Catalog:
    actions: dict[str, Action]  # by Action name
    worlds: dict[str, str]  # domain -> DexBench World task name
    skills: dict[str, Skill]  # by skill name
    tasks: tuple[Task, ...]
    sensors: dict[str, SensorType]  # by sensor type name

    def task(self, task_id: str) -> Task:
        for task in self.tasks:
            if task.id == task_id:
                return task
        raise KeyError(task_id)

    def tasks_in(self, domain: str) -> list[Task]:
        return sorted((t for t in self.tasks if t.domain == domain), key=lambda t: t.id)

    def action_sequence(self, task: Task) -> list[str]:
        """Action of each step in order. Steps naming an unknown skill are skipped."""
        actions = []
        for step in task.steps:
            skill = self.skills.get(step.skill)
            if skill is not None and skill.action:
                actions.append(skill.action)
        return actions

    def action_set(self, task: Task) -> frozenset[str]:
        return frozenset(self.action_sequence(task))

    def actions_used(self) -> set[str]:
        used: set[str] = set()
        for task in self.tasks:
            used |= self.action_set(task)
        return used
