"""What the console shows, read from a run directory (docs/stage-7.md).

The operations view gets the orchestrator's events, each with the same text lines the
command line prints, and the site's robots. The audit view, a separate request, gets
audit.json and a summary of the executor's hidden state from truth.jsonl.
"""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path
from typing import Any

from fleet.audit.report import CHECKS, RESULT_TEXT
from fleet.orchestrator.log import format_event

REPO = Path(__file__).resolve().parents[2]
RUNS, SCENARIOS = REPO / "runs", REPO / "scenarios"
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,80}")
HEAD = 24  # "t=   35.6  HT  ACTION   " in fleet/orchestrator/log.py; detail lines are indented 23


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def scenario_stems(folder: Path) -> list[str]:
    """sN_*.toml and xN_*.toml, as `python -m fleet run-all` finds them."""
    return sorted(p.stem for p in folder.glob("*.toml") if p.stem[:1] in "sx" and p.stem[1:2].isdigit())


def summary(folder: Path) -> dict[str, Any]:
    """One line about a run for the run list: end time, tasks done and planned, the audit's outcome."""
    events = read_jsonl(folder / "events.jsonl")
    found: dict[str, Any] = {
        "end": max((e["t"] for e in events), default=0),
        "done": sum(1 for e in events if e["kind"] == "ACTION" and e["action"] == "TASK_DONE"),
        "planned": sum(len(e["tasks"]) for e in events if e["kind"] == "PLAN")}
    audit = folder / "audit.json"
    if audit.is_file():
        report = json.loads(audit.read_text(encoding="utf-8"))
        found["audit"] = {"passed": report["passed"], "expected": report["expected"],
                          "unknown": sum(c["ABSTAINED"] for c in report["counts"].values()),
                          "errors": sum(c["ERROR"] for c in report["counts"].values())}
    return found


def with_text(event: dict[str, Any]) -> dict[str, Any]:
    lines = format_event(event)
    return {**event, "text": lines[0][HEAD:], "more": [line[HEAD - 1:] for line in lines[1:]]}


class RunStore:
    def __init__(self, runs: Path = RUNS, scenarios: Path = SCENARIOS):
        self.runs, self.scenarios = Path(runs), Path(scenarios)

    def run_dir(self, name: str) -> Path | None:
        if not NAME.fullmatch(name or "") or ".." in name:
            return None
        folder = self.runs / name
        return folder if (folder / "events.jsonl").is_file() else None

    def scenario(self, name: str) -> dict[str, Any]:
        path = self.scenarios / f"{name}.toml"
        if not NAME.fullmatch(name or "") or not path.is_file():
            return {}
        with path.open("rb") as handle:
            return tomllib.load(handle)

    def robots(self, name: str) -> list[dict[str, Any]]:
        site = self.scenarios / self.scenario(name).get("inputs", {}).get("site", "site.toml")
        if not site.is_file():
            return []
        with site.open("rb") as handle:
            robots = tomllib.load(handle).get("robots", {})
        return [{"id": robot, "domain": entry.get("domain", ""), "sensors": entry.get("sensors", [])}
                for robot, entry in robots.items()]

    def listing(self) -> list[dict[str, Any]]:
        """Every scenario and every run, one entry per name, with a one-line summary of the run."""
        names = set(scenario_stems(self.scenarios))
        if self.runs.is_dir():
            names |= {p.name for p in self.runs.iterdir() if (p / "events.jsonl").is_file() and NAME.fullmatch(p.name)}
        entries = []
        for name in sorted(names):
            body, folder = self.scenario(name), self.run_dir(name)
            entry = {"name": name, "description": body.get("description", ""), "scenario": bool(body),
                     "run": folder is not None}
            if folder is not None:
                try:
                    entry.update(summary(folder))
                except (OSError, ValueError, KeyError, TypeError) as exc:  # a run rewriting it, or an older format
                    entry["unreadable"] = f"{type(exc).__name__}: {exc}"  # listed, so the others still show
            entries.append(entry)
        return entries

    def operations(self, name: str) -> dict[str, Any] | None:
        """The operations view: the orchestrator's log only."""
        folder = self.run_dir(name)
        if folder is None:
            return None
        events = [with_text(e) for e in read_jsonl(folder / "events.jsonl")]
        robots = self.robots(name)
        planned = [e["robot"] for e in events if e["kind"] == "PLAN"]
        if sorted(r["id"] for r in robots) != sorted(planned):  # a run without its scenario file: robots from the log
            known = {r["id"]: r for r in robots}
            robots = [known.get(robot, {"id": robot, "domain": "", "sensors": []}) for robot in planned]
        return {"name": name, "description": self.scenario(name).get("description", ""), "robots": robots,
                "end": max((e["t"] for e in events), default=0), "events": events}

    def audit(self, name: str) -> dict[str, Any] | None:
        """The audit view: after the run, the audit and the executor's hidden state."""
        folder = self.run_dir(name)
        if folder is None:
            return None
        report = folder / "audit.json"
        truth = folder / "truth.jsonl"
        return {"name": name, "labels": {"checks": CHECKS, "results": RESULT_TEXT},
                "audit": json.loads(report.read_text(encoding="utf-8")) if report.is_file() else None,
                "hidden": hidden_summary(read_jsonl(truth)) if truth.is_file() else None}


def hidden_summary(truth: list[dict[str, Any]]) -> dict[str, Any]:
    """What the executor knew and the orchestrator never saw: injected faults, real link cuts,
    occlusions, teleoperation, world changes, dropped messages and rejected commands."""
    init = next((r for r in truth if r["kind"] == "INIT"), {"faults": []})
    links, open_links = [], {}
    occlusions, open_occlusions = [], {}
    teleop, open_teleop = [], {}
    found: dict[str, list[dict[str, Any]]] = {"faults": [], "effects": [], "drops": [], "rejected": []}
    for r in truth:
        kind = r["kind"]
        if kind == "LINK":
            key = (r["path"], r["robot"])
            if not r["up"]:
                open_links[key] = {"robot": r["robot"], "path": r["path"], "down": r["t"], "up": None, "cause": r.get("cause", "")}
            elif key in open_links:
                links.append({**open_links.pop(key), "up": r["t"]})
        elif kind == "OCCLUSION":
            if r["hidden"]:
                open_occlusions[r["fault"]] = {"robot": r["robot"], "fault": r["fault"], "subjects": r["subjects"],
                                               "sensors": r.get("sensors", []), "start": r["t"], "end": None}
            elif r["fault"] in open_occlusions:
                occlusions.append({**open_occlusions.pop(r["fault"]), "end": r["t"], "why": r.get("why", "")})
        elif kind == "OPERATOR" and r["phase"] == "teleop_start":
            open_teleop[r["ticket"]] = {"robot": r["robot"], "ticket": r["ticket"], "start": r["t"]}
        elif kind == "OPERATOR" and r["phase"] == "teleop_end":
            teleop.append({**open_teleop.pop(r["ticket"], {"robot": r["robot"], "ticket": r["ticket"], "start": r["t"]}),
                           "end": r["t"], "status": r["status"], "changes": r.get("changes", [])})
        elif kind == "FAULT":
            found["faults"].append({k: r.get(k) for k in ("t", "robot", "cmd_id", "fault", "skill", "report", "effect")})
        elif kind == "EFFECT":
            found["effects"].append({"t": r["t"], "robot": r["robot"], "cmd_id": r["cmd_id"], "changes": r["changes"]})
        elif kind == "DROP":
            found["drops"].append({k: r.get(k) for k in ("t", "robot", "message", "cmd_id", "why")})
        elif kind == "CMD_RECEIVED" and not r.get("accepted", True):
            found["rejected"].append({k: r.get(k) for k in ("t", "robot", "cmd_id", "skill", "reason")})
    end = next((r["t"] for r in reversed(truth) if r["kind"] == "FINAL"), None)
    return {"injected": init.get("faults", []), "links": links + list(open_links.values()),
            "occlusions": occlusions + list(open_occlusions.values()),
            "teleop": teleop + list(open_teleop.values()), "end": end, **found}
