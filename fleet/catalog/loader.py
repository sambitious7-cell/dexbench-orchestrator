"""Reads the catalog from TOML files.

Loading is lenient: a missing field gets an empty default so that validate() can
report every problem at once with the file it came from. Only unreadable TOML
raises CatalogError.
"""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any

from .model import Action, Catalog, SensorType, Skill, Step, Task

DEFAULT_ROOT = Path(__file__).resolve().parents[2] / "catalog"


class CatalogError(Exception):
    pass


def load_catalog(root: Path | str = DEFAULT_ROOT) -> Catalog:
    root = Path(root)
    taxonomy = _read(root / "dexbench.toml")
    actions = {
        entry.get("name", ""): Action(entry.get("code", ""), entry.get("name", ""), entry.get("definition", ""))
        for entry in taxonomy.get("actions", [])
    }
    worlds = dict(taxonomy.get("worlds", {}))

    registry = _read(root / "skills.toml")
    defaults = registry.get("defaults", {})
    skills = {name: _skill(name, {**defaults, **body}) for name, body in registry.get("skills", {}).items()}

    tasks = tuple(
        _task(_read(path), path.relative_to(root).as_posix())
        for path in sorted((root / "tasks").rglob("*.toml"))
    )
    sensors = {name: _sensor(name, body) for name, body in _read(root / "sensors.toml").get("sensors", {}).items()}
    return Catalog(actions=actions, worlds=worlds, skills=skills, tasks=tasks, sensors=sensors)


def _read(path: Path) -> dict[str, Any]:
    try:
        with path.open("rb") as handle:
            return tomllib.load(handle)
    except FileNotFoundError as exc:
        raise CatalogError(f"{path.name}: file not found") from exc
    except tomllib.TOMLDecodeError as exc:
        raise CatalogError(f"{path.name}: {exc}") from exc


def _skill(name: str, body: dict[str, Any]) -> Skill:
    retry = body.get("retry", {})
    return Skill(
        name=name,
        kind=body.get("kind", ""),
        action=body.get("action"),
        summary=body.get("summary", ""),
        params=tuple(body.get("params", ())),
        pre=tuple(body.get("pre", ())),
        post=tuple(body.get("post", ())),
        evidence=tuple(body.get("evidence", ())),
        rerun=body.get("rerun", ""),
        on_link_loss=body.get("on_link_loss", ""),
        clear_view=body.get("clear_view"),
        retry_max=retry.get("max", 0),
        retry_variants=tuple(retry.get("variants", ())),
        nominal_s=body.get("nominal_s", 0.0),
        dexbench_skill=body.get("dexbench_skill"),
    )


def _sensor(name: str, body: dict[str, Any]) -> SensorType:
    return SensorType(
        name=name,
        path=body.get("path", ""),
        period_s=body.get("period_s", 0.0),
        fields=tuple(body.get("fields", ())),
        noise=dict(body.get("noise", {})),
    )


def _task(body: dict[str, Any], source: str) -> Task:
    steps = tuple(
        Step(skill=step.get("skill", ""), args=dict(step.get("args", {})), foreach=step.get("foreach"))
        for step in body.get("steps", ())
    )
    return Task(
        id=body.get("id", ""),
        domain=body.get("domain", ""),
        name=body.get("name", ""),
        world=body.get("world", False),
        instruction=body.get("instruction", ""),
        priority=body.get("priority", 0),
        resources=tuple(body.get("resources", ())),
        params=dict(body.get("params", {})),
        steps=steps,
        success=tuple(body.get("success", {}).get("all", ())),
        source=source,
    )
