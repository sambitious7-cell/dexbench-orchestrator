"""Work order → task runs → steps with bound skills and arguments.

A task run is one task from the work order, executed by one robot. Its steps come
from the task definition with every placeholder bound (fleet.catalog.expand_steps),
and each step carries its skill's pre and post conditions bound to the step's
arguments. Nothing here depends on the world; planning uses the catalog only.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any

from fleet.catalog import Catalog, Predicate, Skill, Task, expand_predicates, expand_steps, render_instruction
from fleet.protocol import Response
from fleet.site import Site


class WorkOrderError(Exception):
    pass


def load_work_order(path: Path | str, catalog: Catalog, site: Site) -> dict[str, list[str]]:
    """Task ids per robot, in order. Every robot in the site gets a queue (possibly empty)."""
    path = Path(path)
    try:
        with path.open("rb") as handle:
            queues = tomllib.load(handle).get("queues", {})
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise WorkOrderError(f"{path.name}: {exc}") from exc
    known = {task.id: task for task in catalog.tasks}
    order: dict[str, list[str]] = {}
    for robot, task_ids in queues.items():
        if robot not in site.robots:
            raise WorkOrderError(f"{path.name}: robot {robot!r} is not in site.toml")
        for task_id in task_ids:
            task = known.get(task_id)
            if task is None:
                raise WorkOrderError(f"{path.name}: {robot} has unknown task {task_id!r}")
            if task.domain != site.robots[robot].domain:
                raise WorkOrderError(f"{path.name}: {task_id} is a {task.domain} task, but {robot} works in {site.robots[robot].domain}")
        order[robot] = list(task_ids)
    return {robot: order.get(robot, []) for robot in site.robots}


class StepStatus(str, Enum):
    PENDING = "PENDING"  # not sent yet, or about to be sent again (retry or resend)
    IN_FLIGHT = "IN_FLIGHT"  # command sent, waiting for the robot's final response
    VERIFYING = "VERIFYING"  # final response known, waiting for observations to decide
    CLEARING = "CLEARING"  # a clear-view motion is out so the cameras can see the target
    DONE = "DONE"  # outcome observed
    ESCALATED = "ESCALATED"  # handed to the operator with a ticket


@dataclass
class StepRun:
    index: int  # 1-based position in the task
    skill: Skill
    args: dict[str, Any]
    pre: list[Predicate]
    post: list[Predicate]
    status: StepStatus = StepStatus.PENDING
    cmd_id: str | None = None
    sent_at: int | None = None
    response: Response | None = None  # the final response (SUCCEEDED or FAILED)
    received_at: int | None = None
    deadline: int | None = None  # give up waiting for observations at this tick
    since: int = 0  # cell-clock tick; only observations sampled at or after it are evidence
    cleared: bool = False  # a clear-view motion was already used for this attempt
    attempts: list[dict[str, Any]] = field(default_factory=list)  # one entry per execution, oldest first

    @property
    def max_attempts(self) -> int:
        return 1 + self.skill.retry_max

    def next_variant(self) -> str | None:
        """Variant for the next execution: none for attempt 1, retry.variants[k-2] for attempt k."""
        attempt = len(self.attempts) + 1
        return None if attempt == 1 else self.skill.retry_variants[attempt - 2]


@dataclass
class TaskRun:
    run_id: str  # "<task id>#<occurrence>", e.g. "MF-2#1"
    task: Task
    robot: str
    instruction: str
    steps: list[StepRun]
    success: list[Predicate]
    status: str = "PENDING"  # PENDING, RUNNING, VERIFYING, DONE, ESCALATED, DEFERRED (R1, docs/stage-5.md)
    started: int | None = None
    ended: int | None = None
    verify_since: int | None = None
    verify_deadline: int | None = None
    history: list[str] = field(default_factory=list)

    def current_step(self) -> StepRun | None:
        for step in self.steps:
            if step.status is not StepStatus.DONE:
                return step
        return None


def plan_task(catalog: Catalog, task_id: str, robot: str, occurrence: int = 1) -> TaskRun:
    task = catalog.task(task_id)
    steps = []
    for bound in expand_steps(task):
        skill = catalog.skills[bound.skill]
        steps.append(StepRun(
            index=bound.index,
            skill=skill,
            args=bound.args,
            pre=expand_predicates(skill.pre, bound.args),
            post=expand_predicates(skill.post, bound.args),
        ))
    return TaskRun(
        run_id=f"{task.id}#{occurrence}",
        task=task,
        robot=robot,
        instruction=render_instruction(task),
        steps=steps,
        success=expand_predicates(task.success, task.params),
    )


def plan_queues(catalog: Catalog, work_order: dict[str, list[str]]) -> dict[str, list[TaskRun]]:
    queues: dict[str, list[TaskRun]] = {}
    for robot, task_ids in work_order.items():
        seen: dict[str, int] = {}
        runs = []
        for task_id in task_ids:
            seen[task_id] = seen.get(task_id, 0) + 1
            runs.append(plan_task(catalog, task_id, robot, seen[task_id]))
        queues[robot] = runs
    return queues
