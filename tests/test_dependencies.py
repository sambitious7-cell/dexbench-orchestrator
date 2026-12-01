"""The project runs on the Python standard library alone.

Reviewers run it with a plain Python 3.11+ and no `pip install`. This test fails if
any module in fleet/ or tests/ imports something outside the standard library and
the project's own packages. Optional tooling that needs a third-party package (for
example a USD replay viewer) belongs outside fleet/ and tests/.
"""

import ast
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROJECT_PACKAGES = {"fleet", "tests"}
CHECKED_FOLDERS = ("fleet", "tests")


def top_level_imports(source: str) -> set[str]:
    """First component of every absolute import; relative imports stay inside the project."""
    names: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.add(node.module.split(".")[0])
    return names


def third_party(names: set[str]) -> list[str]:
    return sorted(name for name in names if name not in sys.stdlib_module_names and name not in PROJECT_PACKAGES)


class StandardLibraryOnlyTest(unittest.TestCase):
    def test_no_third_party_imports(self):
        found = {}
        for folder in CHECKED_FOLDERS:
            for path in sorted((ROOT / folder).rglob("*.py")):
                bad = third_party(top_level_imports(path.read_text(encoding="utf-8")))
                if bad:
                    found[path.relative_to(ROOT).as_posix()] = bad
        self.assertEqual({}, found)

    def test_scanner_flags_third_party_modules(self):
        source = "\n".join([
            "from __future__ import annotations",
            "import json, tomllib",
            "import numpy as np",
            "from yaml import safe_load",
            "from fleet.catalog import load_catalog",
            "from .model import Task",
            "def later():\n    import rich",
        ])
        self.assertEqual(["numpy", "rich", "yaml"], third_party(top_level_imports(source)))


if __name__ == "__main__":
    unittest.main()
