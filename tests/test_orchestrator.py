"""The orchestrator's judgement parts, without the executor: belief, three-valued
predicate evaluation, verdict rules, and work-order checks."""

import tempfile
import unittest
from pathlib import Path

from fleet.catalog import load_catalog
from fleet.orchestrator.belief import OCCLUDED, WAITING, Belief
from fleet.orchestrator.evaluate import Truth, check, combine
from fleet.orchestrator.planner import WorkOrderError, load_work_order, plan_task
from fleet.orchestrator.planner import StepStatus
from fleet.orchestrator.recovery import journal_rule, resume_decision, resume_point
from fleet.orchestrator.verifier import Act, Outcome, classify, decide, judge_task, verdict_for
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


class MeasurementErrorTest(unittest.TestCase):
    """The orchestrator treats a reading within the sensor's error of a bound as UNKNOWN."""

    def truth(self, pred, observation, kinds, robot="MF"):
        belief = Belief()
        belief.ingest(observation)
        return check(pred, robot, belief, kinds, 0, CATALOG.sensors)

    def torque(self, value):
        return seen(10, "MF.tool_controller", "tool_controller", "bracket_1.S4", torque_nm=value)

    def test_measure_in_range_has_true_false_and_unknown_bands(self):
        pred = {"pred": "measure_in_range", "quantity": "torque_nm", "target": "bracket_1.S4",
                "min": 1.08, "max": 1.32, "source": "tool_controller"}
        error = CATALOG.sensors["tool_controller"].noise["torque_nm"]
        self.assertEqual(0.005, error)
        cases = [(1.2, Truth.TRUE), (1.085, Truth.TRUE), (1.084, Truth.UNKNOWN), (1.081, Truth.UNKNOWN),
                 (1.075, Truth.UNKNOWN), (1.074, Truth.FALSE), (0.7, Truth.FALSE), (1.316, Truth.UNKNOWN), (1.33, Truth.FALSE)]
        for value, expected in cases:
            self.assertIs(expected, self.truth(pred, self.torque(value), ["tool_controller"]).truth, value)

    def test_the_unknown_note_names_the_bound(self):
        pred = {"pred": "measure_in_range", "quantity": "torque_nm", "target": "bracket_1.S4", "min": 1.08, "max": 1.32}
        result = self.truth(pred, self.torque(1.081), ["tool_controller"])
        self.assertIn("±0.005 of the bound 1.08", result.note)

    def test_negate_flips_true_and_false_but_keeps_unknown(self):
        pred = {"pred": "measure_in_range", "quantity": "torque_nm", "target": "bracket_1.S4", "min": 1.08, "negate": True}
        self.assertIs(Truth.FALSE, self.truth(pred, self.torque(1.2), ["tool_controller"]).truth)
        self.assertIs(Truth.TRUE, self.truth(pred, self.torque(0.7), ["tool_controller"]).truth)
        self.assertIs(Truth.UNKNOWN, self.truth(pred, self.torque(1.081), ["tool_controller"]).truth)

    def test_a_field_without_error_is_exact(self):
        pred = {"pred": "measure_in_range", "quantity": "residue_spots", "target": "table_4", "max": 0}
        spots = seen(10, "HT.cam_fixed", "cam_fixed", "table_4", residue_spots=0)
        self.assertIs(Truth.TRUE, self.truth(pred, spots, ["cam_fixed"], "HT").truth)

    def test_pose_within_uses_both_errors(self):
        pred = {"pred": "pose_within", "object": "box_33", "target": "pallet_1.L1.S2", "tol_mm": 10, "tol_deg": 3}

        def pose(place, mm, deg):
            return seen(10, "LG.cam_overhead", "cam_overhead", "box_33", place=place, pose_error_mm=mm, pose_error_deg=deg)

        cases = [(("pallet_1.L1.S2", 9.7, 1.0), Truth.TRUE), (("pallet_1.L1.S2", 9.9, 1.0), Truth.UNKNOWN),
                 (("pallet_1.L1.S2", 10.3, 1.0), Truth.FALSE), (("pallet_1.L1.S2", 2.0, 2.95), Truth.UNKNOWN),
                 (("pallet_1.L1.S2", 2.0, 3.2), Truth.FALSE), (("infeed_1", 2.0, 1.0), Truth.FALSE)]
        for args, expected in cases:
            self.assertIs(expected, self.truth(pred, pose(*args), ["cam_overhead"], "LG").truth, args)


class VerdictRulesTest(unittest.TestCase):
    T, F, U, W = Truth.TRUE, Truth.FALSE, Truth.UNKNOWN, Truth.WAITING

    def test_outcome_from_post_and_pre(self):
        T, F, U, W = self.T, self.F, self.U, self.W
        for pre in (T, F, U, W):
            self.assertIs(Outcome.DONE, classify(T, pre, timed_out=False))
        self.assertIs(Outcome.RETRYABLE, classify(F, T, timed_out=False))
        self.assertIs(Outcome.CHANGED, classify(F, F, timed_out=False))
        for post, pre in ((F, U), (F, W), (U, T), (U, F), (W, T), (U, U)):
            self.assertIsNone(classify(post, pre, timed_out=False), (post, pre))
            self.assertIs(Outcome.UNCLEAR, classify(post, pre, timed_out=True), (post, pre))

    def test_verdict_for_every_response_and_outcome(self):
        expected = {
            (SUCCEEDED, Outcome.DONE): "V1", (SUCCEEDED, Outcome.RETRYABLE): "V2",
            (SUCCEEDED, Outcome.CHANGED): "V2", (SUCCEEDED, Outcome.UNCLEAR): "V7",
            (FAILED, Outcome.DONE): "V3", (FAILED, Outcome.RETRYABLE): "V4",
            (FAILED, Outcome.CHANGED): "V5", (FAILED, Outcome.UNCLEAR): "V6",
        }
        for (status, outcome), rule in expected.items():
            self.assertEqual(rule, verdict_for(status, outcome).rule, (status, outcome))
        self.assertTrue(verdict_for(FAILED, Outcome.DONE).confirmed)  # V3: the outcome is observed
        self.assertFalse(verdict_for(SUCCEEDED, Outcome.CHANGED).confirmed)

    def test_action_for_every_outcome_policy_and_budget(self):
        expected = {
            # (outcome, rerun, retries left): (rule, act, priority)
            (Outcome.DONE, "SAFE", 0): ("A1", Act.PROCEED, None),
            (Outcome.DONE, "NEVER_BLIND", 1): ("A1", Act.PROCEED, None),
            (Outcome.RETRYABLE, "SAFE", 1): ("A2", Act.RETRY, None),
            (Outcome.RETRYABLE, "VERIFY_FIRST", 1): ("A2", Act.RETRY, None),
            (Outcome.RETRYABLE, "NEVER_BLIND", 1): ("A2", Act.RETRY, None),
            (Outcome.RETRYABLE, "VERIFY_FIRST", 0): ("A3", Act.ESCALATE, "P2"),
            (Outcome.CHANGED, "SAFE", 1): ("A4", Act.ESCALATE, "P1"),
            (Outcome.CHANGED, "VERIFY_FIRST", 1): ("A4", Act.ESCALATE, "P1"),
            (Outcome.CHANGED, "NEVER_BLIND", 1): ("A4", Act.ESCALATE, "P1"),
            (Outcome.UNCLEAR, "SAFE", 1): ("A5", Act.RETRY, None),
            (Outcome.UNCLEAR, "SAFE", 0): ("A6", Act.ESCALATE, "P1"),
            (Outcome.UNCLEAR, "VERIFY_FIRST", 1): ("A6", Act.ESCALATE, "P1"),
            (Outcome.UNCLEAR, "NEVER_BLIND", 1): ("A6", Act.ESCALATE, "P1"),
        }
        for (outcome, rerun, left), (rule, act, priority) in expected.items():
            decision = decide(outcome, rerun, left)
            self.assertEqual((rule, act, priority), (decision.rule, decision.act, decision.priority), (outcome, rerun, left))

    def test_never_blind_retries_only_when_the_start_condition_is_observed(self):
        acts = {outcome: decide(outcome, "NEVER_BLIND", 1).act for outcome in Outcome}
        self.assertEqual({Outcome.DONE: Act.PROCEED, Outcome.RETRYABLE: Act.RETRY,
                          Outcome.CHANGED: Act.ESCALATE, Outcome.UNCLEAR: Act.ESCALATE}, acts)

    def test_task_rules(self):
        self.assertEqual("T1", judge_task(Truth.TRUE, timed_out=False).rule)
        self.assertEqual("T2", judge_task(Truth.FALSE, timed_out=False).rule)
        self.assertIsNone(judge_task(Truth.WAITING, timed_out=False))
        self.assertEqual("T3", judge_task(Truth.UNKNOWN, timed_out=True).rule)


class RecoveryRulesTest(unittest.TestCase):
    def test_one_rule_per_journal_state(self):
        expected = {"NOT_RECEIVED": ("J1", "RESEND"), "RUNNING": ("J2", "WAIT"),
                    "SUCCEEDED": ("J3", "USE_STORED"), "FAILED": ("J3", "USE_STORED")}
        for status, (rule, action) in expected.items():
            self.assertEqual((rule, action), (journal_rule(status).rule, journal_rule(status).action), status)

    def test_the_resume_point_never_skips_a_step_that_is_not_done(self):
        run = plan_task(CATALOG, "MF-2", "MF")
        self.assertIs(run.steps[0], resume_point(run))
        for step in run.steps[:4]:
            step.status = StepStatus.DONE
        self.assertIs(run.steps[4], resume_point(run))
        run.steps[2].status = StepStatus.PENDING  # step 3 is no longer confirmed
        self.assertIs(run.steps[2], resume_point(run))  # resume there, not at step 5
        for step in run.steps:
            step.status = StepStatus.DONE
        self.assertIsNone(resume_point(run))  # nothing left: the task check comes next

    def test_resume_needs_the_start_condition_observed_true(self):
        self.assertEqual("A8", resume_decision(Truth.TRUE, timed_out=False).rule)
        self.assertEqual(("A9", "P1"), (resume_decision(Truth.FALSE, False).rule, resume_decision(Truth.FALSE, False).priority))
        self.assertIsNone(resume_decision(Truth.UNKNOWN, timed_out=False))
        self.assertEqual("A9", resume_decision(Truth.UNKNOWN, timed_out=True).rule)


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
