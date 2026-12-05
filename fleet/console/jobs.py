"""The console's buttons: the existing commands, run as they would be from a terminal.

Only three commands exist here, built as argument lists (no shell):
    run      python -m fleet run scenarios/<scenario>.toml --quiet
    run-all  python -m fleet run-all
    test     python -m unittest
The screen shows their output and exit code. Nothing that rewrites the recorded hashes
(`run-all --record`) is offered (docs/stage-7.md). One command runs at a time.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from .data import REPO, RUNS, RunStore, scenario_stems

TIMEOUTS = {"run": 120, "run-all": 600, "test": 900}
MAX_OUTPUT = 200_000  # characters kept from the end of the output


class JobError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


class Jobs:
    def __init__(self, store: RunStore, python: str = sys.executable, repo: Path = REPO):
        self.store, self.python, self.repo = store, python, repo
        self._lock = threading.Lock()

    def command(self, request: dict[str, Any]) -> tuple[str, list[str]]:
        """(kind, arguments after the interpreter) for an allowed request; JobError otherwise."""
        kind = request.get("command")
        own_runs = self.store.runs.resolve() != RUNS.resolve()
        if kind == "run":
            stem = request.get("scenario")
            if not isinstance(stem, str) or stem not in scenario_stems(self.store.scenarios):
                raise JobError(400, f"알 수 없는 시나리오: {stem!r}")
            args = ["-m", "fleet", "run", self._shown(self.store.scenarios / f"{stem}.toml"), "--quiet"]
            return kind, args + (["--out", str(self.store.runs / stem)] if own_runs else [])
        if kind == "run-all":
            return kind, ["-m", "fleet", "run-all"] + (["--out", str(self.store.runs)] if own_runs else [])
        if kind == "test":
            return kind, ["-m", "unittest"]
        raise JobError(400, "콘솔은 run, run-all, test만 실행합니다. 해시 기록 갱신(run-all --record)은 명령줄에서만 합니다")

    def run(self, request: dict[str, Any]) -> dict[str, Any]:
        kind, args = self.command(request)
        if not self._lock.acquire(blocking=False):
            raise JobError(409, "다른 명령이 실행 중입니다")
        try:
            started = time.monotonic()
            env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
            try:
                done = subprocess.run([self.python, *args], cwd=self.repo, env=env, capture_output=True,
                                      timeout=TIMEOUTS[kind], check=False)
                code, output = done.returncode, (done.stdout + done.stderr).decode("utf-8", errors="replace")
            except subprocess.TimeoutExpired:
                code, output = None, f"{TIMEOUTS[kind]}초 안에 끝나지 않아 멈춤"
            return {"command": "python " + " ".join(args), "exit": code,
                    "seconds": round(time.monotonic() - started, 1), "output": output[-MAX_OUTPUT:]}
        finally:
            self._lock.release()

    def _shown(self, path: Path) -> str:
        try:
            return path.resolve().relative_to(self.repo.resolve()).as_posix()
        except ValueError:
            return str(path)
