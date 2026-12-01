"""Human-readable views of the catalog: a terminal summary and a Markdown table."""

from __future__ import annotations

from typing import Any

from .binding import UnboundPlaceholder, iterate_foreach, render_instruction, resolve
from .model import Catalog, Predicate, Task


def text_summary(catalog: Catalog) -> str:
    manipulation = [s for s in catalog.skills.values() if s.kind == "manipulation"]
    utility = [s for s in catalog.skills.values() if s.kind == "utility"]
    used = catalog.actions_used()
    lines = [
        f"Catalog: {len(catalog.worlds)} domains, {len(catalog.tasks)} tasks, "
        f"{len(manipulation)} skills (+{len(utility)} utility), "
        f"{len(used)} of {len(catalog.actions)} DexBench Actions"
    ]
    for domain, world in catalog.worlds.items():
        lines += ["", f"{domain}  (World: {world})"]
        for task in catalog.tasks_in(domain):
            mark = "World" if task.world else ""
            lines.append(f"  {task.id:<5} {mark:<5} {task.name}")
            lines.append(f"              {steps_text(catalog, task)}")
            lines.append(f"              지시문: {_instruction(task)}")
    lines += ["", "Actions used:     " + ", ".join(_by_code(catalog, used))]
    lines.append("Actions not used: " + ", ".join(_by_code(catalog, set(catalog.actions) - used)))
    return "\n".join(lines)


def markdown_table(catalog: Catalog) -> str:
    rows = [
        "| 도메인 | ID | 작업 | 스킬 순서 (Action) | 성공 조건 |",
        "|---|---|---|---|---|",
    ]
    for domain in catalog.worlds:
        for task in catalog.tasks_in(domain):
            name = f"**{task.name}** (World)" if task.world else task.name
            success = "<br>".join(success_text(task))
            rows.append(f"| {domain} | {task.id} | {name} | {steps_text(catalog, task)} | {success} |")
    used = catalog.actions_used()
    rows += ["", f"Action {len(used)}개: " + ", ".join(_by_code(catalog, used))]
    return "\n".join(rows)


def steps_text(catalog: Catalog, task: Task) -> str:
    parts = []
    for step in task.steps:
        skill = catalog.skills.get(step.skill)
        action = skill.action if skill and skill.action else "?"
        repeat = ""
        if step.foreach:
            try:
                repeat = f" ×{len(iterate_foreach(step.foreach, task.params))}"
            except (UnboundPlaceholder, ValueError):
                repeat = " ×?"
        parts.append(f"{step.skill} ({action}){repeat}")
    return " → ".join(parts)


def success_text(task: Task) -> list[str]:
    """Success predicates with parameters bound; a foreach is shown as 'for x in [...]'."""
    texts = []
    for predicate in task.success:
        foreach = predicate.get("foreach")
        scope = dict(task.params)
        suffix = ""
        if foreach:
            (var, spec), = foreach.items()
            try:
                values = resolve(spec, task.params)
                suffix = f", {var} ∈ {{{', '.join(map(str, values))}}}"
            except UnboundPlaceholder:
                suffix = f", {var} ∈ ?"
            scope[var] = f"{{{var}}}"  # keep the loop variable visible
        body = {key: value for key, value in predicate.items() if key != "foreach"}
        try:
            texts.append(predicate_text(resolve(body, scope)) + suffix)
        except UnboundPlaceholder as exc:
            texts.append(f"? (undefined {exc.name})")
    return texts


def predicate_text(p: Predicate) -> str:
    name = p.get("pred")
    if name == "at":
        text = f"at({p['object']}, {p['place']})"
    elif name == "in_hand":
        text = f"in_hand({p['object']})"
    elif name == "hand_empty":
        text = "hand_empty"
    elif name == "pose_within":
        text = f"pose({p['object']}) within {p['tol_mm']} mm / {p['tol_deg']}° of {p['target']}"
    elif name == "stable":
        text = f"stable({p['object']}, {p['seconds']} s)"
    elif name == "measure_in_range":
        text = f"{p['quantity']}({p['target']}) {_range(p.get('min'), p.get('max'))}"
        if p.get("source"):
            text += f" [{p['source']}]"
    elif name == "state_is":
        text = f"{p['target']} is {p['state']}"
    else:
        text = f"{name}(?)"
    return f"not {text}" if p.get("negate") else text


def _range(low: Any, high: Any) -> str:
    if low is not None and high is not None:
        return f"= {low}" if low == high else f"in [{low}, {high}]"
    return f"≥ {low}" if low is not None else f"≤ {high}"


def _instruction(task: Task) -> str:
    try:
        return render_instruction(task)
    except UnboundPlaceholder as exc:
        return f"{task.instruction}  (undefined parameter {exc.name})"


def _by_code(catalog: Catalog, names: set[str]) -> list[str]:
    return [a.name for a in sorted(catalog.actions.values(), key=lambda a: a.code) if a.name in names]
