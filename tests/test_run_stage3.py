"""Stage 3 end to end: verdicts, retries and tickets (docs/stage-3.md, 검증).

1. S2  confirmed failure, then a retry with the next variant and a new cmd_id
2. S6  success reported but not observed, irreversible skill: a ticket, no automatic retry
       (from stage 5 the scripted operator fixes it and the run finishes every task)
3. X1  a reading within the measurement error of a bound: no automatic retry
4. X2  failure reported but the outcome observed: proceed without re-running
5. none of the scenario's fault data reaches the orchestrator's event log
"""

import inspect
import json
import tempfile
import unittest
from pathlib import Path

from fleet.orchestrator.core import Orchestrator
from fleet.run import run

SCENARIOS = Path(__file__).resolve().parents[1] / "scenarios"
NAMES = ("s1_normal", "s2_confirmed_failure", "s6_success_not_observed", "x1_torque_at_boundary", "x2_failed_but_done")


def setUpModule():
    global TMP, RESULTS
    TMP = tempfile.TemporaryDirectory()
    RESULTS = {name: run(SCENARIOS / f"{name}.toml", Path(TMP.name) / name) for name in NAMES}


def tearDownModule():
    TMP.cleanup()


def events(name):
    return RESULTS[name].orchestrator.log.records


def truth(name):
    text = (RESULTS[name].out_dir / "truth.jsonl").read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines()]


def step_events(name, kind, task_run, step):
    return [e for e in events(name) if e["kind"] == kind and e.get("task_run") == task_run and e.get("step") == step]


def actions(name, task_run):
    return [e for e in events(name) if e["kind"] == "ACTION" and e["task_run"] == task_run]


def received(name, skill, **args):
    return [r for r in truth(name) if r["kind"] == "CMD_RECEIVED" and r["skill"] == skill
            and all(r["args"].get(k) == v for k, v in args.items())]


def done_tasks(name):
    return sum(len(loop.done) for loop in RESULTS[name].orchestrator.loops.values())


class S2ConfirmedFailureTest(unittest.TestCase):
    def test_the_first_failure_is_confirmed_then_retried_with_the_next_variant(self):
        verdicts = step_events("s2_confirmed_failure", "VERDICT", "RT-1#1", 1)
        self.assertEqual([("V4", "RETRYABLE", 1), ("V1", "DONE", 2)],
                         [(v["rule"], v["outcome"], v["attempt"]) for v in verdicts])
        first = verdicts[0]
        self.assertEqual("FAILED", first["response"])
        self.assertEqual({"TRUE"}, {item["result"] for item in first["pre"]})  # drink on the shelf, hand empty
        retry = [a for a in actions("s2_confirmed_failure", "RT-1#1") if a["action"] == "RETRY"]
        self.assertEqual(["A2"], [a["rule"] for a in retry])
        self.assertIn("variant=alt_grasp", retry[0]["detail"])

    def test_the_retry_is_a_new_execution_with_a_new_cmd_id(self):
        commands = step_events("s2_confirmed_failure", "CMD", "RT-1#1", 1)
        self.assertEqual([(1, None), (2, "alt_grasp")], [(c["attempt"], c["variant"]) for c in commands])
        self.assertEqual(2, len({c["cmd_id"] for c in commands}))
        runs = received("s2_confirmed_failure", "pick.constrained", object="drink_1")
        self.assertEqual([c["cmd_id"] for c in commands], [r["cmd_id"] for r in runs])
        effects = {r["cmd_id"]: r["changes"] for r in truth("s2_confirmed_failure") if r["kind"] == "EFFECT"}
        self.assertEqual([], effects[runs[0]["cmd_id"]])  # the failed grasp changed nothing
        self.assertTrue(effects[runs[1]["cmd_id"]])

    def test_the_run_still_finishes_every_task_without_a_ticket(self):
        self.assertEqual(12, done_tasks("s2_confirmed_failure"))
        self.assertEqual([], RESULTS["s2_confirmed_failure"].orchestrator.tickets)


class S6TicketTest(unittest.TestCase):
    def test_success_not_observed_on_an_irreversible_skill_opens_a_ticket(self):
        [verdict] = step_events("s6_success_not_observed", "VERDICT", "RT-3#1", 2)
        self.assertEqual(("V2", "CHANGED", "SUCCEEDED"), (verdict["rule"], verdict["outcome"], verdict["response"]))
        self.assertEqual({"FALSE"}, {item["result"] for item in verdict["pre"]})
        [escalation] = [a for a in actions("s6_success_not_observed", "RT-3#1") if a["action"] == "ESCALATE"]
        self.assertEqual("A4", escalation["rule"])

        [ticket] = RESULTS["s6_success_not_observed"].orchestrator.tickets
        self.assertEqual(("TK-001", "P1", "RT", "RT-3#1", 2, "affix.label", "NEVER_BLIND"),
                         (ticket["ticket"], ticket["priority"], ticket["robot"], ticket["task_run"],
                          ticket["step"], ticket["skill"], ticket["rerun"]))
        self.assertEqual("V2 SUCCESS_NOT_OBSERVED", ticket["verdict"])
        self.assertEqual(1, len(ticket["attempts"]))
        self.assertTrue(any("NEVER_BLIND" in item for item in ticket["must_not"]))
        adhered = [o for o in ticket["observations"] if o["check"] == "label_17 is adhered"]
        self.assertEqual("FALSE", adhered[0]["result"])
        self.assertEqual(("state", "lifted"), (adhered[0]["readings"][0]["field"], adhered[0]["readings"][0]["value"]))
        self.assertIn("자율 재개", ticket["resume_when"])
        self.assertTrue(ticket["request"])
        self.assertEqual(1, sum(1 for e in events("s6_success_not_observed") if e["kind"] == "TICKET"))

    def test_the_robot_never_presses_the_label_again_and_the_operator_fixes_it(self):
        self.assertEqual(1, len(step_events("s6_success_not_observed", "CMD", "RT-3#1", 2)))
        self.assertEqual(1, len(received("s6_success_not_observed", "affix.label")))
        [end] = [r for r in truth("s6_success_not_observed") if r["kind"] == "OPERATOR" and r["phase"] == "teleop_end"]
        self.assertEqual(("RT", "TK-001", "DONE"), (end["robot"], end["ticket"], end["status"]))
        self.assertIn({"subject": "label_17", "field": "state", "from": "lifted", "to": "adhered"}, end["changes"])
        modes = {robot: loop.mode.value for robot, loop in RESULTS["s6_success_not_observed"].orchestrator.loops.items()}
        self.assertEqual({"RT": "IDLE", "LG": "IDLE", "MF": "IDLE", "HT": "IDLE"}, modes)
        self.assertEqual(12, done_tasks("s6_success_not_observed"))


class X1BoundaryTest(unittest.TestCase):
    def test_a_reading_within_the_error_of_the_bound_is_unknown_and_not_retried(self):
        [verdict] = step_events("x1_torque_at_boundary", "VERDICT", "MF-2#1", 5)
        self.assertEqual(("V7", "UNCLEAR"), (verdict["rule"], verdict["outcome"]))
        torque = [item for item in verdict["evidence"] if "torque_nm" in item["check"]][0]
        self.assertEqual("UNKNOWN", torque["result"])
        self.assertIn("within ±0.005 of the bound 1.08", torque["note"])
        [escalation] = [a for a in actions("x1_torque_at_boundary", "MF-2#1") if a["action"] == "ESCALATE"]
        self.assertEqual("A6", escalation["rule"])
        self.assertEqual(1, len(step_events("x1_torque_at_boundary", "CMD", "MF-2#1", 5)))
        self.assertEqual(1, len(received("x1_torque_at_boundary", "fasten.torque", screw="bracket_1.S4")))

    def test_it_waits_for_the_deadline_before_deciding(self):
        [response] = [e for e in events("x1_torque_at_boundary")
                      if e["kind"] == "RESP" and e["status"] == "SUCCEEDED" and e["cmd_id"] == "MF-0005"]
        [verdict] = step_events("x1_torque_at_boundary", "VERDICT", "MF-2#1", 5)
        self.assertAlmostEqual(1.5, verdict["t"] - response["t"], places=6)

    def test_the_hidden_torque_was_in_spec_so_unknown_was_the_honest_answer(self):
        records = truth("x1_torque_at_boundary")
        [effect] = [r for r in records if r["kind"] == "EFFECT" and r["cmd_id"] == "MF-0005"]
        torque = [c["to"] for c in effect["changes"] if (c["subject"], c["field"]) == ("bracket_1.S4", "torque_nm")]
        self.assertEqual(1.081, torque[-1])  # within [1.08, 1.32], but not provably so
        # The operator re-tightened it to a value the sensors can confirm; the robot did not.
        [end] = [r for r in records if r["kind"] == "OPERATOR" and r["phase"] == "teleop_end"]
        self.assertIn({"subject": "bracket_1.S4", "field": "torque_nm", "from": 1.081, "to": 1.2}, end["changes"])
        self.assertEqual(1.2, records[-1]["world"]["bracket_1.S4"]["torque_nm"])


class X2FailedButDoneTest(unittest.TestCase):
    def test_failure_reported_but_outcome_observed_proceeds_without_rerunning(self):
        [verdict] = step_events("x2_failed_but_done", "VERDICT", "LG-1#1", 3)
        self.assertEqual(("V3", "DONE", "FAILED"), (verdict["rule"], verdict["outcome"], verdict["response"]))
        [proceed] = [a for a in actions("x2_failed_but_done", "LG-1#1") if a["action"] == "VERIFY_TASK"]
        self.assertEqual("A1", proceed["rule"])
        self.assertIn("다시 실행하지 않음", proceed["detail"])
        self.assertEqual(1, len(step_events("x2_failed_but_done", "CMD", "LG-1#1", 3)))
        self.assertEqual(1, len(received("x2_failed_but_done", "place", object="box_31")))
        self.assertEqual(12, done_tasks("x2_failed_but_done"))


class FaultsStayWithTheExecutorTest(unittest.TestCase):
    FAULTED = NAMES[1:]
    FORBIDDEN_KEYS = {"fault", "faults", "nth", "robot_reason", "apply", "set", "seed", "effect"}

    def test_the_event_log_has_no_scenario_name_fault_id_or_fault_field(self):
        for name in self.FAULTED:
            text = (RESULTS[name].out_dir / "events.jsonl").read_text(encoding="utf-8")
            self.assertNotIn(name, text)
            fault_ids = [f["fault"] for f in truth(name)[0]["faults"]]
            self.assertTrue(fault_ids, name)
            for fault_id in fault_ids:
                self.assertNotIn(fault_id, text)
            for event in events(name):
                self.assertFalse(self.FORBIDDEN_KEYS & set(event), (name, event["kind"]))

    def test_the_faults_did_happen_on_the_executor_side(self):
        for name in self.FAULTED:
            self.assertEqual(1, sum(1 for r in truth(name) if r["kind"] == "FAULT"), name)

    def test_the_orchestrator_starts_from_the_same_plan_in_every_scenario(self):
        def plan(name):
            return [(e["robot"], e["tasks"]) for e in events(name) if e["kind"] == "PLAN"]

        for name in self.FAULTED:
            self.assertEqual(plan("s1_normal"), plan(name), name)

    def test_the_orchestrator_takes_only_the_catalog_site_work_order_and_log(self):
        parameters = list(inspect.signature(Orchestrator.__init__).parameters)
        self.assertEqual(["self", "catalog", "site", "work_order", "log"], parameters)

    def test_a_faulted_scenario_is_reproducible(self):
        again = run(SCENARIOS / "s2_confirmed_failure.toml", Path(TMP.name) / "s2_again")
        self.assertEqual(RESULTS["s2_confirmed_failure"].hashes, again.hashes)


if __name__ == "__main__":
    unittest.main()
