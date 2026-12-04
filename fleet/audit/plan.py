"""Each task run's bound steps and conditions, from the catalog alone.

The audit does not use the orchestrator's planner, so the two cannot share a
mistake in it; both bind arguments with the same shared catalog functions.
A task run id is "<task id>#<occurrence>", e.g. "MF-2#1".
"""

from __future__ import annotations

from dataclasses import dataclass

from fleet.catalog import Catalog, Predicate, Skill, expand_predicates, expand_steps

STEP_POST, STEP_PRE, TASK_SUCCESS = "step_post", "step_pre", "task_success"


@dataclass(frozen=True)
class StepSpec:
    index: int
    skill: Skill
    pre: tuple[Predicate, ...]
    post: tuple[Predicate, ...]


@dataclass(frozen=True)
class TaskSpec:
    run_id: str
    steps: tuple[StepSpec, ...]
    success: tuple[Predicate, ...]


class Plans:
    def __init__(self, catalog: Catalog):
        self.catalog = catalog
        self._tasks: dict[str, TaskSpec] = {}

    def task(self, run_id: str) -> TaskSpec:
        if run_id not in self._tasks:
            task = self.catalog.task(run_id.split("#")[0])
            steps = []
            for bound in expand_steps(task):
                skill = self.catalog.skills[bound.skill]
                steps.append(StepSpec(bound.index, skill, tuple(expand_predicates(skill.pre, bound.args)),
                                      tuple(expand_predicates(skill.post, bound.args))))
            self._tasks[run_id] = TaskSpec(run_id, tuple(steps), tuple(expand_predicates(task.success, task.params)))
        return self._tasks[run_id]

    def step(self, run_id: str, index: int) -> StepSpec:
        return self.task(run_id).steps[index - 1]

    def goal(self, run_id: str, index: int | None, goal_kind: str) -> tuple[Predicate, ...]:
        """The state an operator ticket asks for (docs/decisions.md D-37)."""
        if goal_kind == TASK_SUCCESS:
            return self.task(run_id).success
        step = self.step(run_id, index)
        return step.pre if goal_kind == STEP_PRE else step.post
