"""The orchestrator cannot read the executor's hidden state.

The assignment allows the upper system to judge only from robot responses and
observations. This test enforces it structurally: no module in fleet.orchestrator
imports fleet.sim or fleet.audit, the executor does not import the orchestrator
either, and the audit, which reads both logs after the run, imports neither side.
"""

import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

SIDES = ("fleet.orchestrator", "fleet.sim", "fleet.audit", "fleet.run", "fleet.console", "fleet.replay")

FORBIDDEN = {
    "fleet.orchestrator": ("fleet.sim", "fleet.audit", "fleet.run"),
    "fleet.sim": ("fleet.orchestrator", "fleet.audit", "fleet.run"),
    # the audit scores from the two logs and the shared definitions, so it shares no code (and no bug)
    # with either side (docs/stage-6.md)
    "fleet.audit": ("fleet.orchestrator", "fleet.sim", "fleet.run", "fleet.console", "fleet.replay"),
    # the USD replay draws the executor's record after the run, like the audit it reads only the logs
    # (it may reuse the audit's world replay) and never the orchestrator or the executor (docs/stage-8.md)
    "fleet.replay": ("fleet.orchestrator", "fleet.sim", "fleet.run", "fleet.console", "fleet.repro"),
    # the console shows logs: it may use the orchestrator's text formatter and the audit's labels, but no
    # judging, executing or scoring code, and it runs commands only as subprocesses (docs/stage-7.md)
    "fleet.console": ("fleet.sim", "fleet.run", "fleet.repro", "fleet.audit.checks", "fleet.audit.hidden",
                      "fleet.audit.observe", "fleet.audit.plan", "fleet.audit.rules")
                     + tuple(f"fleet.orchestrator.{m}" for m in ("belief", "core", "dispatcher", "evaluate", "link",
                                                                 "operator_desk", "planner", "recovery",
                                                                 "robot_loop", "verifier")),
    # shared modules must not depend on either side
    "fleet.catalog": SIDES,
    "fleet.protocol": SIDES,
    "fleet.site": SIDES,
    "fleet.jsonlog": SIDES,
}


def module_name(path: Path) -> str:
    parts = list(path.relative_to(ROOT).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def imported_modules(source: str, module: str, is_package: bool = False) -> set[str]:
    """Absolute names of everything `source` imports, with relative imports resolved."""
    package = module.split(".") if is_package else module.split(".")[:-1]
    names: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = package[: len(package) - node.level + 1]
                prefix = ".".join(base + ([node.module] if node.module else []))
            else:
                prefix = node.module or ""
            if prefix:
                names.add(prefix)
            names.update(f"{prefix}.{alias.name}" if prefix else alias.name for alias in node.names)
    return names


def violations(module: str, imports: set[str]) -> list[str]:
    for owner, banned in FORBIDDEN.items():
        if module == owner or module.startswith(owner + "."):
            return sorted(name for name in imports if any(name == b or name.startswith(b + ".") for b in banned))
    return []


class PackageBoundaryTest(unittest.TestCase):
    def test_orchestrator_and_executor_stay_apart(self):
        found = {}
        for owner in FORBIDDEN:
            base = ROOT / Path(*owner.split("."))
            paths = sorted(base.rglob("*.py")) if base.is_dir() else [base.with_suffix(".py")]
            for path in paths:
                module = module_name(path)
                imports = imported_modules(path.read_text(encoding="utf-8"), module, path.name == "__init__.py")
                bad = violations(module, imports)
                if bad:
                    found[module] = bad
        self.assertEqual({}, found)


class ImportScannerTest(unittest.TestCase):
    """The scanner itself must catch every import form, or the test above proves nothing."""

    def check(self, source, module="fleet.orchestrator.runner"):
        return violations(module, imported_modules(source, module))

    def test_catches_absolute_imports(self):
        self.assertTrue(self.check("import fleet.sim"))
        self.assertTrue(self.check("import fleet.sim.world as w"))
        self.assertTrue(self.check("from fleet.sim.world import World"))
        self.assertTrue(self.check("from fleet import audit"))

    def test_catches_relative_imports(self):
        self.assertTrue(self.check("from ..sim import world"))
        self.assertTrue(self.check("from .. import sim"))
        self.assertTrue(self.check("from ..audit.score import grade"))

    def test_catches_imports_inside_functions(self):
        self.assertTrue(self.check("def peek():\n    from fleet.sim import world\n    return world"))

    def test_allows_shared_packages(self):
        self.assertFalse(self.check("from fleet.catalog import load_catalog"))
        self.assertFalse(self.check("from ..catalog import Task"))
        self.assertFalse(self.check("from . import planner"))
        self.assertFalse(self.check("import fleet.simulation_notes"))  # a name that only starts with "sim"

    def test_executor_may_not_import_the_orchestrator(self):
        self.assertTrue(self.check("from fleet.orchestrator import runner", module="fleet.sim.executor"))

    def test_the_audit_may_read_neither_side(self):
        self.assertTrue(self.check("from fleet.orchestrator.evaluate import check", module="fleet.audit.checks"))
        self.assertTrue(self.check("from ..sim.world import World", module="fleet.audit.hidden"))
        self.assertFalse(self.check("from fleet.catalog.predicates import holds", module="fleet.audit.hidden"))


if __name__ == "__main__":
    unittest.main()
