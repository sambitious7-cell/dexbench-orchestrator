"""Reproducibility across processes and machines (docs/stage-6.md).

    rerun_in_child  runs every scenario again in a child process with a different string
                    hash seed (PYTHONHASHSEED), so an iteration order that depends on string
                    hashing cannot reach the logs unnoticed
    the record      scenarios/expected.sha256, in sha256sum format: the SHA-256 of every
                    output file. run-all on another machine compares against it; without
                    Python, `shasum -a 256 -c scenarios/expected.sha256` does the same.
                    The record is the reference value; that another machine reproduces it is
                    shown only by running there (docs/stage-6.md, 기기별 확인)
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from fleet.run import OUTPUTS, REPO, SCENARIOS, sha256

RECORD = SCENARIOS / "expected.sha256"


def record_key(stem: str, name: str) -> str:
    return f"runs/{stem}/{name}"


def read_record(path: Path = RECORD) -> dict[str, str] | None:
    if not path.exists():
        return None
    record = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        digest, _, name = line.partition("  ")
        if digest and name:
            record[name.strip()] = digest.strip()
    return record


def matches_record(record: dict[str, str], stem: str, hashes: dict[str, str]) -> bool:
    return all(record.get(record_key(stem, name)) == digest for name, digest in hashes.items())


def write_record(hashes: dict[str, dict[str, str]], path: Path = RECORD) -> None:
    lines = [f"{digest}  {record_key(stem, name)}" for stem in sorted(hashes) for name, digest in hashes[stem].items()]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


def child_hash_seed() -> str:
    return "2" if os.environ.get("PYTHONHASHSEED") == "1" else "1"


@dataclass(frozen=True)
class ChildRun:
    """A second `run-all --once` in a child process: its exit code, the SHA-256 of every output it
    wrote, and the end of its error output."""

    returncode: int
    hashes: dict[str, dict[str, str]]
    errors: str

    @property
    def ok(self) -> bool:
        """The child exited cleanly and wrote every output. Matching hashes alone are not enough:
        a child that wrote its files and then failed is not a clean rerun."""
        return self.returncode == 0 and all(len(found) == len(OUTPUTS) for found in self.hashes.values())

    def status(self, stem: str, hashes: dict[str, str]) -> str:
        if not self.ok:
            return "FAIL"
        return "same" if self.hashes.get(stem) == hashes else "DIFF"


def rerun_in_child(stems: list[str]) -> ChildRun:
    with tempfile.TemporaryDirectory() as tmp:
        env = {**os.environ, "PYTHONHASHSEED": child_hash_seed()}
        child = subprocess.run([sys.executable, "-m", "fleet", "run-all", "--once", "--out", tmp], cwd=REPO, env=env,
                               stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=False)
        hashes = {stem: {name: sha256(Path(tmp, stem, name)) for name in OUTPUTS if Path(tmp, stem, name).exists()}
                  for stem in stems}
    return ChildRun(child.returncode, hashes, child.stderr.decode("utf-8", errors="replace")[-2000:])
