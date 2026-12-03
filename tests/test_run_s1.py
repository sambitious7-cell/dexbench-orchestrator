"""Scenario S1 end to end: four robots, twelve tasks, no faults.

Checks the stage 2 goal: every step and task is confirmed from observations, the
four robots work at the same time, the hidden final world agrees with every
verdict, and two runs produce byte-identical logs.
"""

import tempfile
import unittest
from pathlib import Path

from fleet.catalog import expand_predicates
from fleet.run import run
from fleet.sim import effects
from fleet.sim.world import World

SCENARIO = Path(__file__).resolve().parents[1] / "scenarios" / "s1_normal.toml"


class S1Test(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.result = run(SCENARIO, Path(cls.tmp.name) / "a")
        cls.events = cls.result.orchestrator.log.records
        cls.truth = (Path(cls.tmp.name) / "a" / "truth.jsonl").read_text(encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def of_kind(self, kind):
        return [e for e in self.events if e["kind"] == kind]

    def test_all_twelve_tasks_finish_and_no_robot_holds(self):
        self.assertTrue(self.result.finished)
        loops = self.result.orchestrator.loops
        self.assertEqual({"IDLE"}, {loop.mode.value for loop in loops.values()})
        self.assertEqual(12, sum(len(loop.done) for loop in loops.values()))

    def test_every_step_and_task_is_confirmed_from_observations(self):
        verdicts = self.of_kind("VERDICT")
        self.assertEqual({("step", "V1"), ("task", "T1")}, {(v["scope"], v["rule"]) for v in verdicts})
        self.assertEqual(len(self.of_kind("CMD")), sum(1 for v in verdicts if v["scope"] == "step"))
        for verdict in verdicts:
            for item in verdict["evidence"]:
                self.assertEqual("TRUE", item["result"], item)
                self.assertTrue(item["readings"], item)
                for reading in item["readings"]:
                    self.assertGreaterEqual(reading["t"], 0.0)

    def test_step_evidence_was_sampled_after_the_robot_reported(self):
        sent = {e["cmd_id"]: e["sent"] for e in self.of_kind("RESP") if e["status"] == "SUCCEEDED"}
        for verdict in (v for v in self.of_kind("VERDICT") if v["scope"] == "step"):
            for item in verdict["evidence"]:
                for reading in item["readings"]:
                    self.assertGreaterEqual(reading["t"], sent[verdict["cmd_id"]], (verdict["cmd_id"], reading))

    def test_the_four_robots_work_at_the_same_time(self):
        spans = {}
        for e in self.events:
            if e["kind"] == "TASK":
                spans.setdefault(e["robot"], [e["t"], e["t"]])
            if e["kind"] == "ACTION" and e["action"] == "TASK_DONE":
                spans[e["robot"]][1] = e["t"]
        self.assertEqual({"RT", "LG", "MF", "HT"}, set(spans))
        busy_from = max(start for start, _ in spans.values())
        busy_until = min(end for _, end in spans.values())
        self.assertGreater(busy_until - busy_from, 45.0)  # all four busy for most of the run

    def test_the_hidden_final_world_agrees_with_every_task_verdict(self):
        import json

        final = [json.loads(line) for line in self.truth.splitlines()][-1]
        self.assertEqual("FINAL", final["kind"])
        world = World({"all": final["world"]})
        for loop in self.result.orchestrator.loops.values():
            for task_run in loop.done:
                success = expand_predicates(task_run.task.success, task_run.task.params)
                self.assertEqual([], effects.unmet(success, task_run.robot, world), task_run.run_id)

    def test_the_orchestrator_never_sees_the_scenario(self):
        text = (Path(self.tmp.name) / "a" / "events.jsonl").read_text(encoding="utf-8")
        self.assertNotIn("s1_normal", text)
        self.assertNotIn("seed", text)

    def test_two_runs_write_byte_identical_logs(self):
        again = run(SCENARIO, Path(self.tmp.name) / "b")
        self.assertEqual(self.result.hashes, again.hashes)


if __name__ == "__main__":
    unittest.main()
