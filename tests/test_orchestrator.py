"""The orchestrator's judgement parts, without the executor: belief, three-valued
predicate evaluation, verdict rules, and work-order checks."""

import tempfile
import unittest
from pathlib import Path

from fleet.catalog import load_catalog
from fleet.orchestrator.belief import OCCLUDED, WAITING, Belief
from fleet.orchestrator.evaluate import Truth, check, combine
from fleet.orchestrator.planner import WorkOrderError, load_work_order, plan_task
from fleet.orchestrator.verifier import T1, UNHANDLED, V1, judge_step, judge_task
from fleet.protocol import FAILED, SUCCEEDED, Observation, SubjectView
from fleet.site import load_site

SCENARIOS = Path(__file__).resolve().parents[1] / "scenarios"
CATALOG = load_catalog()


def seen(tick, sensor, kind, subject, **fields):
    return Observation(sensor, kind, sensor.split(".")[0], tick, (SubjectView(subject, True, fields),))


def hidden(tick, sensor, kind, subject):
    return Observation(sensor, kind, sensor.split(".")[0], tick, (SubjectView(subject, False),))


class BeliefTest(unittest.TestCase):
    def test_only_readings_at_or_after_since_count(self):
        belief = Belief()
        belief.ingest(seen(10, "LG.cam_fixed", "cam_fixed", "box_31", place="cage_1.slot_3"))
        self.assertEqual(WAITING, belief.lookup("box_31", "place", ["cam_fixed"], since=11))
        self.assertEqual("cage_1.slot_3", belief.lookup("box_31", "place", ["cam_fixed"], since=10).value)

    def test_a_hidden_subject_is_occluded_not_false(self):
        belief = Belief()
        belief.ingest(hidden(20, "MF.cam_fixed", "cam_fixed", "bracket_1.S4"))
        self.assertEqual(OCCLUDED, belief.lookup("bracket_1.S4", "state", ["cam_fixed"], since=15))

    def test_sensor_kinds_outside_the_allowed_set_are_ignored(self):
        belief = Belief()
        belief.ingest(seen(10, "LG.cam_fixed", "cam_fixed", "box_33", place="pallet_1.L1.S2"))
        self.assertEqual(WAITING, belief.lookup("box_33", "place", ["cam_overhead"], since=0))

    def test_a_run_of_equal_values_keeps_its_start(self):
        belief = Belief()
        for tick in (10, 15, 20):
            belief.ingest(seen(tick, "LG.cam_overhead", "cam_overhead", "box_33", moving=False))
        self.assertEqual(10, belief.lookup("box_33", "moving", ["cam_overhead"], since=0).since)
        belief.ingest(seen(25, "LG.cam_overhead", "cam_overhead", "box_33", moving=True))
        self.assertEqual(25, belief.lookup("box_33", "moving", ["cam_overhead"], since=0).since)


class EvaluateTest(unittest.TestCase):
    def evaluate(self, pred, observations, kinds, since, robot="LG"):
        belief = Belief()
        for observation in observations:
            belief.ingest(observation)
        return check(pred, robot, belief, kinds, since, CATALOG.sensors)

    def test_true_false_waiting_unknown(self):
        at_conveyor = {"pred": "at", "object": "box_31", "place": "conveyor_1.infeed"}
        on_conveyor = [seen(30, "LG.cam_fixed", "cam_fixed", "box_31", place="conveyor_1.infeed")]
        in_cage = [seen(30, "LG.cam_fixed", "cam_fixed", "box_31", place="cage_1.slot_3")]
        self.assertIs(Truth.TRUE, self.evaluate(at_conveyor, on_conveyor, ["cam_fixed"], 30).truth)
        self.assertIs(Truth.FALSE, self.evaluate(at_conveyor, in_cage, ["cam_fixed"], 30).truth)
        self.assertIs(Truth.WAITING, self.evaluate(at_conveyor, on_conveyor, ["cam_fixed"], 31).truth)
        occluded = [hidden(30, "LG.cam_fixed", "cam_fixed", "box_31")]
        self.assertIs(Truth.UNKNOWN, self.evaluate(at_conveyor, occluded, ["cam_fixed"], 30).truth)

    def test_a_source_restricts_which_sensor_counts(self):
        torque = {"pred": "measure_in_range", "quantity": "torque_nm", "target": "bracket_1.S4",
                  "min": 1.08, "max": 1.32, "source": "tool_controller"}
        reading = [seen(40, "MF.tool_controller", "tool_controller", "bracket_1.S4", torque_nm=1.2)]
        self.assertIs(Truth.TRUE, self.evaluate(torque, reading, ["tool_controller", "cam_fixed"], 40, "MF").truth)
        result = self.evaluate(torque, reading, ["cam_fixed"], 40, "MF")
        self.assertIs(Truth.UNKNOWN, result.truth)
        self.assertIn("no allowed sensor", result.note)

    def test_stable_waits_for_its_hold_time_after_since(self):
        stable = {"pred": "stable", "object": "box_33", "seconds": 2}
        steady = [seen(t, "LG.cam_overhead", "cam_overhead", "box_33", moving=False) for t in (0, 5, 10, 15, 20, 25)]
        self.assertIs(Truth.WAITING, self.evaluate(stable, steady[:4], ["cam_overhead"], 5).truth)  # held 1.0 s
        self.assertIs(Truth.TRUE, self.evaluate(stable, steady, ["cam_overhead"], 5).truth)  # held 2.0 s
        moving = [seen(10, "LG.cam_overhead", "cam_overhead", "box_33", moving=True)]
        self.assertIs(Truth.FALSE, self.evaluate(stable, moving, ["cam_overhead"], 5).truth)

    def test_combine(self):
        def c(truth):
            return type("C", (), {"truth": truth})()

        self.assertIs(Truth.TRUE, combine([c(Truth.TRUE), c(Truth.TRUE)]))
        self.assertIs(Truth.FALSE, combine([c(Truth.TRUE), c(Truth.FALSE), c(Truth.WAITING)]))
        self.assertIs(Truth.WAITING, combine([c(Truth.TRUE), c(Truth.WAITING), c(Truth.UNKNOWN)]))
        self.assertIs(Truth.UNKNOWN, combine([c(Truth.TRUE), c(Truth.UNKNOWN)]))


class VerdictRulesTest(unittest.TestCase):
    def test_step_rules_in_stage_2(self):
        self.assertIs(V1, judge_step(SUCCEEDED, Truth.TRUE, timed_out=False))
        self.assertIsNone(judge_step(SUCCEEDED, Truth.WAITING, timed_out=False))
        self.assertIsNone(judge_step(SUCCEEDED, Truth.UNKNOWN, timed_out=False))
        self.assertIs(UNHANDLED, judge_step(SUCCEEDED, Truth.UNKNOWN, timed_out=True))
        self.assertIs(UNHANDLED, judge_step(SUCCEEDED, Truth.FALSE, timed_out=False))
        self.assertIs(UNHANDLED, judge_step(FAILED, Truth.TRUE, timed_out=False))

    def test_task_rules_in_stage_2(self):
        self.assertIs(T1, judge_task(Truth.TRUE, timed_out=False))
        self.assertIsNone(judge_task(Truth.WAITING, timed_out=False))
        self.assertIs(UNHANDLED, judge_task(Truth.FALSE, timed_out=False))


class WorkOrderTest(unittest.TestCase):
    def setUp(self):
        self.site = load_site(SCENARIOS / "site.toml", CATALOG)
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def load(self, text):
        path = Path(self.tmp.name) / "work_order.toml"
        path.write_text(text, encoding="utf-8")
        return load_work_order(path, CATALOG, self.site)

    def test_the_shipped_work_order_gives_every_robot_three_tasks(self):
        order = load_work_order(SCENARIOS / "work_order.toml", CATALOG, self.site)
        self.assertEqual({"RT", "LG", "MF", "HT"}, set(order))
        self.assertTrue(all(len(tasks) == 3 for tasks in order.values()))

    def test_a_task_from_another_domain_is_rejected(self):
        with self.assertRaises(WorkOrderError):
            self.load('[queues]\nRT = ["LG-1"]\n')

    def test_an_unknown_task_or_robot_is_rejected(self):
        with self.assertRaises(WorkOrderError):
            self.load('[queues]\nRT = ["RT-9"]\n')
        with self.assertRaises(WorkOrderError):
            self.load('[queues]\nXX = ["RT-1"]\n')

    def test_planning_binds_skill_conditions_to_step_arguments(self):
        run = plan_task(CATALOG, "MF-2", "MF")
        last_screw = run.steps[4]
        self.assertEqual("fasten.torque", last_screw.skill.name)
        self.assertEqual("bracket_1.S4", last_screw.post[0]["target"])
        self.assertEqual(4, sum(1 for p in run.success if p["pred"] == "state_is"))


if __name__ == "__main__":
    unittest.main()
