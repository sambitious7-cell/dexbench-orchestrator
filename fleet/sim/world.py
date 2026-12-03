"""The executor's hidden world state. The orchestrator never sees this object."""

from __future__ import annotations

import copy
from typing import Any

from fleet.catalog.predicates import FieldRef

_MISSING = object()


class World:
    """Fields of every subject (objects, targets, robots), and which robot cell each is in."""

    def __init__(self, cells: dict[str, dict[str, dict[str, Any]]]):
        self.fields: dict[str, dict[str, Any]] = {}
        self.cell_of: dict[str, str] = {}
        for cell, subjects in cells.items():
            for subject, fields in subjects.items():
                if subject in self.fields:
                    raise ValueError(f"subject {subject!r} appears in two cells")
                self.fields[subject] = dict(fields)
                self.cell_of[subject] = cell

    def subjects_in(self, cell: str) -> list[str]:
        return sorted(subject for subject, owner in self.cell_of.items() if owner == cell)

    def has(self, subject: str, field: str) -> bool:
        return field in self.fields.get(subject, {})

    def get(self, subject: str, field: str, default: Any = None) -> Any:
        return self.fields.get(subject, {}).get(field, default)

    def value(self, ref: FieldRef) -> Any:
        """Ground truth for a predicate field; the sensor source does not matter here."""
        return self.get(ref.subject, ref.field)

    def set(self, subject: str, field: str, value: Any) -> dict[str, Any] | None:
        """Sets a field and returns the change, or None if the value was already that."""
        if subject not in self.fields:
            raise KeyError(f"unknown subject {subject!r}")
        old = self.fields[subject].get(field, _MISSING)
        if old is not _MISSING and old == value and type(old) is type(value):
            return None
        self.fields[subject][field] = value
        return {"subject": subject, "field": field, "from": None if old is _MISSING else old, "to": value}

    def snapshot(self) -> dict[str, dict[str, Any]]:
        return {subject: copy.deepcopy(self.fields[subject]) for subject in sorted(self.fields)}
