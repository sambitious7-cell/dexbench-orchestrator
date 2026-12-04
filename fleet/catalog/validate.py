"""Checks a catalog against the assignment's task rules and the definition format.

Issue rules map to the assignment requirements:
  R2      each domain runs at least three tasks, one of them its DexBench World task
  R3      Action compositions differ within a domain; at least ten Actions overall
  R4      each task has an instruction, a skill sequence and a success condition,
          and each step is a skill labelled with a DexBench Action
  evidence  a condition reads a field that no allowed sensor can report, so it could
          never be confirmed from observations
  schema  a definition does not follow the catalog format (README)

Two tasks have the same Action composition when they use the same set of Actions.
Comparing sets is stricter than comparing sequences, on purpose.
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import combinations
from pathlib import PurePosixPath
from typing import Any

from . import schema
from .binding import UnboundPlaceholder, expand_predicates, iterate_foreach, placeholders, render_instruction, resolve
from .model import Catalog, Predicate, SensorType, Skill, Task
from .predicates import reads

MIN_TASKS_PER_DOMAIN = 3
MIN_ACTIONS_TOTAL = 10


@dataclass(frozen=True)
class Issue:
    rule: str
    where: str
    message: str

    def __str__(self) -> str:
        return f"[{self.rule}] {self.where}: {self.message}"


def validate(
    catalog: Catalog,
    *,
    min_tasks_per_domain: int = MIN_TASKS_PER_DOMAIN,
    min_actions: int = MIN_ACTIONS_TOTAL,
) -> list[Issue]:
    issues: list[Issue] = []
    issues += _check_taxonomy(catalog)
    issues += _check_sensors(catalog)
    for skill in catalog.skills.values():
        issues += _check_skill(catalog, skill)
    issues += _check_task_ids(catalog)
    for task in catalog.tasks:
        issues += _check_task(catalog, task)
    issues += _check_domains(catalog, min_tasks_per_domain, min_actions)
    return list(dict.fromkeys(issues))  # drop repeats from foreach iterations, keep order


# --- taxonomy and skills ---------------------------------------------------------


def _check_taxonomy(catalog: Catalog) -> list[Issue]:
    issues = []
    if not catalog.worlds:
        issues.append(Issue("schema", "dexbench.toml", "no [worlds] defined"))
    codes = [action.code for action in catalog.actions.values()]
    if len(codes) != len(set(codes)):
        issues.append(Issue("schema", "dexbench.toml", "Action codes are not unique"))
    return issues


def _check_sensors(catalog: Catalog) -> list[Issue]:
    issues = []
    if not catalog.sensors:
        issues.append(Issue("schema", "sensors.toml", "no sensors defined"))
    for sensor in catalog.sensors.values():
        where = f"sensors.toml [{sensor.name}]"
        if sensor.path not in schema.SENSOR_PATHS:
            issues.append(Issue("schema", where, f"path must be one of {list(schema.SENSOR_PATHS)}, got {sensor.path!r}"))
        if not _is_number(sensor.period_s) or sensor.period_s <= 0:
            issues.append(Issue("schema", where, "period_s must be a positive number"))
        elif round(sensor.period_s * 10) != sensor.period_s * 10:
            issues.append(Issue("schema", where, "period_s must be a multiple of the 0.1 s tick"))
        if not sensor.fields:
            issues.append(Issue("schema", where, "fields is empty"))
        stray = sorted(set(sensor.noise) - set(sensor.fields))
        if stray:
            issues.append(Issue("schema", where, f"noise for field(s) the sensor does not report: {stray}"))
        if any(not _is_number(amount) or amount < 0 for amount in sensor.noise.values()):
            issues.append(Issue("schema", where, "noise amounts must be non-negative numbers"))
    return issues


def _unobservable(predicate: Predicate, sensors: list[SensorType]) -> list[str]:
    """Fields of the predicate that none of the given sensors can report."""
    missing = []
    for ref in reads(predicate, "{robot}"):
        if not any(ref.field in s.fields and ref.source in (None, s.name) for s in sensors):
            missing.append(ref.field if ref.source is None else f"{ref.field} (source {ref.source})")
    return missing


def _check_skill(catalog: Catalog, skill: Skill) -> list[Issue]:
    where = f"skills.toml [{skill.name}]"
    issues = []

    def add(rule: str, message: str) -> None:
        issues.append(Issue(rule, where, message))

    if skill.kind not in schema.KINDS:
        add("schema", f"kind must be one of {list(schema.KINDS)}, got {skill.kind!r}")
    if skill.kind == "manipulation":
        if skill.action not in catalog.actions:
            add("R4", f"a manipulation skill must name a DexBench Action, got {skill.action!r}")
        if not skill.post:
            add("schema", "a manipulation skill needs a post-condition so its outcome can be checked")
    if skill.kind == "utility" and skill.action:
        add("schema", "utility skills have no Action")
    if skill.kind == "utility" and (skill.pre or skill.post):
        add("schema", "utility skills have no pre or post: they must not change the target, so a lost one can be resent")
    if not skill.summary:
        add("schema", "summary is empty")
    if skill.rerun not in schema.RERUN_POLICIES:
        add("schema", f"rerun must be one of {list(schema.RERUN_POLICIES)}, got {skill.rerun!r}")
    if skill.on_link_loss not in schema.LINK_LOSS_POLICIES:
        add("schema", f"on_link_loss must be one of {list(schema.LINK_LOSS_POLICIES)}, got {skill.on_link_loss!r}")
    if skill.clear_view is not None:
        target = catalog.skills.get(skill.clear_view)
        if target is None or target.kind != "utility":
            add("schema", f"clear_view {skill.clear_view!r} is not a utility skill")
    unknown_sensors = sorted(set(skill.evidence) - set(catalog.sensors))
    if unknown_sensors:
        add("schema", f"unknown sensor(s) in evidence: {unknown_sensors}")
    evidence = [catalog.sensors[name] for name in skill.evidence if name in catalog.sensors]
    if not isinstance(skill.retry_max, int) or skill.retry_max < 0:
        add("schema", "retry.max must be a non-negative integer")
    elif len(skill.retry_variants) != skill.retry_max:
        add("schema", f"retry.variants must name one variant per retry: max={skill.retry_max}, "
                      f"variants={list(skill.retry_variants)}")
    elif len(set(skill.retry_variants)) != len(skill.retry_variants):
        add("schema", "retry.variants contain duplicates")
    if not _is_number(skill.nominal_s) or skill.nominal_s <= 0:
        add("schema", "nominal_s must be a positive number")
    if len(set(skill.params)) != len(skill.params):
        add("schema", "params contain duplicates")

    for label, predicates in (("pre", skill.pre), ("post", skill.post)):
        for i, predicate in enumerate(predicates, 1):
            at = f"{where} {label}[{i}]"
            shape = _check_shape(predicate, at)
            issues += shape
            if "foreach" in predicate:
                issues.append(Issue("schema", at, "foreach is allowed only in task success conditions"))
            stray = sorted(placeholders(predicate) - set(skill.params))
            if stray:
                issues.append(Issue("schema", at, f"refers to {stray}, which are not in params"))
            if not shape and skill.kind == "manipulation":
                missing = _unobservable(predicate, evidence)
                if missing:
                    issues.append(Issue("evidence", at, f"no evidence sensor {list(skill.evidence)} reports {missing}"))
    return issues


# --- tasks -----------------------------------------------------------------------------


def _check_task_ids(catalog: Catalog) -> list[Issue]:
    seen: dict[str, str] = {}
    issues = []
    for task in catalog.tasks:
        if task.id in seen:
            issues.append(Issue("schema", task.source, f"task id {task.id!r} is also used by {seen[task.id]}"))
        else:
            seen[task.id] = task.source
    return issues


def _check_task(catalog: Catalog, task: Task) -> list[Issue]:
    where = task.source or task.id
    issues = []

    def add(rule: str, message: str, at: str = where) -> None:
        issues.append(Issue(rule, at, message))

    if not task.id:
        add("schema", "id is empty")
    if task.domain not in catalog.worlds:
        add("schema", f"unknown domain {task.domain!r}; expected one of {list(catalog.worlds)}")
    if task.source:
        path = PurePosixPath(task.source)
        if path.stem != task.id:
            add("schema", f"file name should be {task.id}.toml")
        if path.parent.name != task.domain:
            add("schema", f"file should be in tasks/{task.domain}/")
    if not task.name:
        add("R4", "name is empty")
    if not isinstance(task.world, bool):
        add("schema", "world must be true or false")
    if task.priority not in schema.PRIORITIES:
        add("schema", f"priority must be one of {list(schema.PRIORITIES)}, got {task.priority!r}")

    if not task.instruction.strip():
        add("R4", "instruction is empty")
    else:
        try:
            render_instruction(task)
        except UnboundPlaceholder as exc:
            add("R4", f"instruction refers to undefined parameter {exc.name!r}")

    if not task.steps:
        add("R4", "no steps: a task needs a skill sequence")
    for i, step in enumerate(task.steps, 1):
        issues += _check_step(catalog, task, step, f"{where} steps[{i}]")

    if not task.success:
        add("R4", "no success condition ([success].all is empty)")
    for i, predicate in enumerate(task.success, 1):
        at = f"{where} success[{i}]"
        shape = _check_shape(predicate, at)
        issues += shape
        if shape:
            continue
        try:
            bound = expand_predicates([predicate], task.params)
        except UnboundPlaceholder as exc:
            add("R4", f"refers to undefined parameter {exc.name!r}", at)
            continue
        except ValueError as exc:
            add("schema", str(exc), at)
            continue
        if not bound:
            add("schema", "foreach list is empty", at)
        for item in bound:
            issues += _check_values(catalog, item, at)
            missing = _unobservable(item, list(catalog.sensors.values()))
            if missing:
                add("evidence", f"no sensor type reports {missing}", at)
    return issues


def _check_step(catalog: Catalog, task: Task, step: Any, where: str) -> list[Issue]:
    skill = catalog.skills.get(step.skill)
    if skill is None:
        return [Issue("R4", where, f"unknown skill {step.skill!r}")]
    if skill.kind != "manipulation":
        return [Issue("R4", where, f"{step.skill!r} is a utility skill; task steps must be skills labelled with an Action")]
    try:
        iterations = iterate_foreach(step.foreach, task.params)
    except UnboundPlaceholder as exc:
        return [Issue("R4", where, f"foreach refers to undefined parameter {exc.name!r}")]
    except ValueError as exc:
        return [Issue("schema", where, str(exc))]
    if not iterations:
        return [Issue("schema", where, "foreach list is empty")]

    issues = []
    for extension in iterations:
        try:
            args = resolve(step.args, {**task.params, **extension})
        except UnboundPlaceholder as exc:
            return [Issue("R4", where, f"argument refers to undefined parameter {exc.name!r}")]
        missing = sorted(set(skill.params) - set(args))
        unknown = sorted(set(args) - set(skill.params))
        if missing:
            issues.append(Issue("R4", where, f"{step.skill} needs argument(s) {missing}"))
        if unknown:
            issues.append(Issue("R4", where, f"{step.skill} does not take argument(s) {unknown}"))
        if missing or unknown:
            return issues
        for label, predicates in (("pre", skill.pre), ("post", skill.post)):
            for predicate in predicates:
                try:
                    bound = resolve(predicate, args)
                except UnboundPlaceholder:
                    continue  # reported once on the skill itself
                issues += _check_values(catalog, bound, f"{where} {step.skill}.{label}")
    return issues


# --- predicates --------------------------------------------------------------------


def _check_shape(predicate: Predicate, where: str) -> list[Issue]:
    name = predicate.get("pred")
    if name not in schema.PREDICATES:
        return [Issue("schema", where, f"unknown predicate {name!r}; expected one of {sorted(schema.PREDICATES)}")]
    required, optional = schema.PREDICATES[name]
    fields = set(predicate) - schema.COMMON_PREDICATE_FIELDS
    issues = []
    missing = sorted(required - fields)
    unknown = sorted(fields - required - optional)
    if missing:
        issues.append(Issue("schema", where, f"{name}: missing field(s) {missing}"))
    if unknown:
        issues.append(Issue("schema", where, f"{name}: unknown field(s) {unknown}"))
    if name == "measure_in_range" and not {"min", "max"} & fields:
        issues.append(Issue("schema", where, "measure_in_range needs min, max, or both"))
    if "negate" in predicate and not isinstance(predicate["negate"], bool):
        issues.append(Issue("schema", where, "negate must be true or false"))
    return issues


def _check_values(catalog: Catalog, predicate: Predicate, where: str) -> list[Issue]:
    """Checks a predicate whose placeholders are already bound."""
    issues = []
    name = predicate.get("pred")
    for key in sorted(schema.NUMERIC_FIELDS & set(predicate)):
        if not _is_number(predicate[key]):
            issues.append(Issue("schema", where, f"{name}.{key} must be a number, got {predicate[key]!r}"))
    for key in sorted(schema.NAME_FIELDS & set(predicate)):
        value = predicate[key]
        if not isinstance(value, str) or not value:
            issues.append(Issue("schema", where, f"{name}.{key} must be a non-empty name, got {value!r}"))
    source = predicate.get("source")
    if source is not None and source not in catalog.sensors:
        issues.append(Issue("schema", where, f"{name}.source {source!r} is not a known sensor"))
    if _is_number(predicate.get("min")) and _is_number(predicate.get("max")) and predicate["min"] > predicate["max"]:
        issues.append(Issue("schema", where, f"{name}: min is greater than max"))
    return issues


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


# --- domain-level rules ---------------------------------------------------------


def _check_domains(catalog: Catalog, min_tasks: int, min_actions: int) -> list[Issue]:
    issues = []
    for domain, world_name in catalog.worlds.items():
        where = f"domain {domain}"
        tasks = catalog.tasks_in(domain)
        if len(tasks) < min_tasks:
            issues.append(Issue("R2", where, f"{len(tasks)} task(s); at least {min_tasks} required"))
        worlds = [task for task in tasks if task.world is True]
        if len(worlds) != 1:
            issues.append(Issue("R2", where, f"exactly one DexBench World task required, found {len(worlds)}"))
        for task in worlds:
            if task.name != world_name:
                issues.append(Issue("R2", task.source, f"World task must be named {world_name!r}, got {task.name!r}"))
        for first, second in combinations(tasks, 2):
            actions = catalog.action_set(first)
            if actions and actions == catalog.action_set(second):
                issues.append(Issue("R3", where, f"{first.id} and {second.id} use the same Actions {sorted(actions)}"))
    used = catalog.actions_used()
    if len(used) < min_actions:
        issues.append(Issue("R3", "catalog", f"{len(used)} distinct Actions used; at least {min_actions} required"))
    return issues
