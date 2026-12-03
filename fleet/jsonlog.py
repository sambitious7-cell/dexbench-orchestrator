"""JSON Lines logs that come out byte-identical for the same run on any machine.

Floats are rounded to four decimals (and -0.0 written as 0.0), tuples become lists,
text is UTF-8 with LF line endings, and NaN or infinity is an error rather than
non-standard JSON.
"""

from __future__ import annotations

import json
from enum import Enum
from pathlib import Path
from typing import Any

DIGITS = 4


def canonical(value: Any) -> Any:
    if isinstance(value, bool) or value is None or isinstance(value, (int, str)):
        return value
    if isinstance(value, float):
        return round(value, DIGITS) + 0.0
    if isinstance(value, Enum):
        return canonical(value.value)
    if isinstance(value, dict):
        return {str(key): canonical(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [canonical(item) for item in value]
    raise TypeError(f"cannot log a {type(value).__name__}")


def dumps(record: dict[str, Any]) -> str:
    return json.dumps(canonical(record), ensure_ascii=False, allow_nan=False, separators=(",", ":"))


class JsonlLog:
    """Keeps every record in memory and, if given a path, writes each one as it arrives."""

    def __init__(self, path: Path | str | None = None):
        self.records: list[dict[str, Any]] = []
        self.path = Path(path) if path is not None else None
        self._file = None
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._file = self.path.open("w", encoding="utf-8", newline="\n")

    def write(self, record: dict[str, Any]) -> dict[str, Any]:
        line = dumps(record)
        stored = json.loads(line)
        self.records.append(stored)
        if self._file is not None:
            self._file.write(line + "\n")
        return stored

    def close(self) -> None:
        if self._file is not None:
            self._file.close()
            self._file = None

    def __enter__(self) -> JsonlLog:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
