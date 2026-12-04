"""Post-run audit (docs/stage-6.md).

Compares every claim in the orchestrator's log (events.jsonl) with the executor's
hidden state at that time (truth.jsonl). It is the only package that reads both, and
only after the run. It imports neither the orchestrator nor the executor
(tests/test_boundaries.py): it uses the shared catalog definitions and the logs.
"""

from __future__ import annotations

import json
import tomllib
from pathlib import Path
from typing import Any

from fleet.catalog import DEFAULT_ROOT, Catalog, load_catalog
from fleet.site import load_site

from .checks import FAULT_KEYS, audit, expectations
from .report import ABSTAINED, CHECKS, ERROR, OK, AuditReport, Expectation, Finding, report_lines, summary_line, write_report

__all__ = ["ABSTAINED", "CHECKS", "ERROR", "FAULT_KEYS", "OK", "AuditReport", "Expectation", "Finding", "audit",
           "audit_run", "expectations", "read_jsonl", "report_lines", "summary_line", "write_report"]


def read_jsonl(path: Path | str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line]


def audit_run(run_dir: Path | str, scenario_path: Path | str, catalog: Catalog | None = None) -> AuditReport:
    """Audit the logs in run_dir. The scenario file gives the site, the scenario's names and [expect]."""
    run_dir, scenario_path = Path(run_dir), Path(scenario_path)
    with scenario_path.open("rb") as handle:
        body = tomllib.load(handle)
    catalog = catalog or load_catalog(DEFAULT_ROOT)
    site = load_site(scenario_path.parent / body.get("inputs", {}).get("site", "site.toml"), catalog)
    names = (body.get("name", scenario_path.stem), scenario_path.stem)
    return audit(read_jsonl(run_dir / "events.jsonl"), read_jsonl(run_dir / "truth.jsonl"), catalog, site,
                 names, body.get("expect"))
