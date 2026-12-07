"""Stage 6: reproducibility across processes and machines, and the audit command
(docs/stage-6.md, 검증 7)."""

import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from fleet.__main__ import main
from fleet.repro import RECORD, ChildRun, child_hash_seed, read_record, record_key
from fleet.run import OUTPUTS, REPO, sha256
from tests.scenario_runs import ALL, SCENARIOS, result


class RecordedHashesTest(unittest.TestCase):
    """The record was written by another process (and is compared on other machines)."""

    def test_every_output_matches_the_recorded_hash(self):
        record = read_record(RECORD)
        self.assertIsNotNone(record, "write it with `python -m fleet run-all --record`")
        self.assertEqual(len(ALL) * len(OUTPUTS), len(record))
        for name in ALL:
            for file, digest in result(name).hashes.items():
                self.assertEqual(record.get(record_key(name, file)), digest, (name, file))

    def test_the_record_is_in_sha256sum_format_with_lf_line_endings(self):
        data = RECORD.read_bytes()
        self.assertNotIn(b"\r", data)
        for line in data.decode("utf-8").splitlines():
            digest, path = line.split("  ")
            self.assertEqual(64, len(digest))
            self.assertRegex(path, r"^runs/[sx]\d[a-z0-9_]*/(events\.jsonl|truth\.jsonl|audit\.json)$")


class SecondProcessTest(unittest.TestCase):
    def test_another_string_hash_seed_gives_the_same_bytes(self):
        name = "x7_operator_contention"  # the most interleaved run: two tickets, a link cut, R1
        with tempfile.TemporaryDirectory() as tmp:
            env = {**os.environ, "PYTHONHASHSEED": child_hash_seed()}
            child = subprocess.run([sys.executable, "-m", "fleet", "run", str(SCENARIOS / f"{name}.toml"), "--out", tmp,
                                    "--quiet"], cwd=REPO, env=env, capture_output=True, check=False)
            self.assertEqual(0, child.returncode, child.stderr)
            self.assertEqual(result(name).hashes, {file: sha256(Path(tmp) / file) for file in OUTPUTS})

    def test_a_child_that_fails_is_not_a_clean_rerun_even_with_the_same_files(self):
        hashes = {name: result(name).hashes for name in ("s1_normal", "s2_confirmed_failure")}
        self.assertEqual("same", ChildRun(0, hashes, "").status("s1_normal", hashes["s1_normal"]))
        self.assertEqual("FAIL", ChildRun(1, hashes, "Traceback ...").status("s1_normal", hashes["s1_normal"]))
        partial = {**hashes, "s2_confirmed_failure": {"events.jsonl": hashes["s2_confirmed_failure"]["events.jsonl"]}}
        self.assertEqual("FAIL", ChildRun(0, partial, "").status("s1_normal", hashes["s1_normal"]))
        other = {**hashes, "s1_normal": {**hashes["s1_normal"], "audit.json": "0" * 64}}
        self.assertEqual("DIFF", ChildRun(0, other, "").status("s1_normal", hashes["s1_normal"]))


class AuditCommandTest(unittest.TestCase):
    def test_audit_scores_a_finished_run_again(self):
        run_dir = result("x1_torque_at_boundary").out_dir
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            status = main(["audit", str(run_dir)])
        self.assertEqual(0, status)
        self.assertIn("사후 검증 통과", out.getvalue())
        self.assertIn("정당한 모름", out.getvalue())
        self.assertEqual(result("x1_torque_at_boundary").hashes["audit.json"], sha256(run_dir / "audit.json"))


if __name__ == "__main__":
    unittest.main()
