"""The audit (docs/stage-6.md, 검증 1–5): it passes every scenario for the right reasons, and it
reports a wrong claim when a log is broken on purpose."""

import copy
import unittest

from fleet.audit import ABSTAINED, ERROR, OK, audit
from fleet.catalog import load_catalog
from fleet.site import load_site
from tests.scenario_runs import ALL, SCENARIOS, events, result, truth

CATALOG = load_catalog()
SITE = load_site(SCENARIOS / "site.toml", CATALOG)


class EveryScenarioTest(unittest.TestCase):
    def test_every_scenario_passes_and_meets_its_expectations(self):
        for name in ALL:
            report = result(name).audit
            self.assertEqual([], report.errors, name)
            self.assertIs(True, report.expected, (name, [e for e in report.expectations if not e.ok]))
            [replay] = report.of("replay")
            self.assertEqual(OK, replay.result, name)  # INIT + every recorded change = FINAL

    def test_every_claim_kind_is_checked(self):
        report = result("s5_concurrent").audit
        for check in ("replay", "verdict", "task", "resume", "operator", "execution", "link", "rules", "blind",
                      "final", "freshness"):
            self.assertTrue(report.of(check), check)

    def test_the_normal_run_has_37_step_and_12_task_verdicts_all_right(self):
        report = result("s1_normal").audit
        self.assertEqual((37, {OK}), (len(report.of("verdict")), {f.result for f in report.of("verdict")}))
        self.assertEqual((12, {OK}), (len(report.of("task")), {f.result for f in report.of("task")}))
        self.assertEqual(12, len(report.of("final", OK)))

    def test_each_unknown_was_justified_and_the_work_was_in_fact_done(self):
        for name, robot, step, why in (("x1_torque_at_boundary", "MF", "MF-2#1 5/6", "측정 오차"),
                                       ("x5_view_stays_blocked", "LG", "LG-3#1 3/3", "가려짐"),
                                       ("x7_operator_contention", "MF", "MF-2#1 5/6", "가려짐")):
            [unknown] = result(name).audit.of("verdict", ABSTAINED)
            self.assertEqual((robot, "DONE"), (unknown.robot, unknown.truth), name)
            self.assertTrue(unknown.what.startswith(step), name)
            self.assertIn(why, unknown.why, name)
        self.assertIn("1.081", result("x1_torque_at_boundary").audit.of("verdict", ABSTAINED)[0].why)

    def test_steps_ran_again_only_after_an_execution_without_result(self):
        expected = {"s2_confirmed_failure": 1, "s4b_stack_not_done": 1, "s4d_fasten_not_done": 1,
                    "s5_concurrent": 1, "x7_operator_contention": 1}
        for name in ALL:
            reruns = [f for f in result(name).audit.of("execution") if f.claim == "재실행"]
            self.assertEqual(expected.get(name, 0), len(reruns), name)
            self.assertEqual({OK}, {f.result for f in reruns} or {OK}, name)


def rescore(name, change_events=None, change_truth=None):
    """Audit a copy of a scenario's logs after breaking them on purpose."""
    logged, hidden = copy.deepcopy(events(name)), copy.deepcopy(truth(name))
    if change_events:
        change_events(logged)
    if change_truth:
        change_truth(hidden)
    return audit(logged, hidden, CATALOG, SITE, (name,))


def first(items, **fields):
    return next(e for e in items if all(e.get(k) == v for k, v in fields.items()))


class BrokenLogTest(unittest.TestCase):
    """The audit must be able to fail; otherwise passing proves nothing."""

    def assertWrong(self, report, check):
        self.assertTrue(report.of(check, ERROR), (check, [f for f in report.findings if f.result != OK]))

    def test_a_success_claimed_for_a_failed_grasp(self):
        def claim_done(log):
            first(log, kind="VERDICT", rule="V4").update(rule="V3", outcome="DONE")
        self.assertWrong(rescore("s2_confirmed_failure", claim_done), "verdict")

    def test_an_unknown_where_the_cameras_saw_everything(self):
        def claim_unknown(log):
            first(log, kind="VERDICT", scope="step").update(rule="V7", outcome="UNCLEAR")
        report = rescore("s1_normal", claim_unknown)
        self.assertWrong(report, "verdict")
        self.assertIn("판정할 수 있었음", report.of("verdict", ERROR)[0].why)

    def test_a_command_sent_while_the_link_was_down(self):
        def send_during_outage(log):
            down = log.index(first(log, kind="LINK", robot="MF", state="DOWN"))
            log.insert(down + 1, {**first(log, kind="CMD", robot="MF"), "t": log[down]["t"]})
        self.assertWrong(rescore("s4c_fasten_done", send_during_outage), "rules")

    def test_fault_data_in_the_orchestrator_log(self):
        def leak(log):
            first(log, kind="ACTION")["detail"] += " fault-s2-grasp-miss"
            first(log, kind="CMD")["nth"] = 1
        report = rescore("s2_confirmed_failure", leak)
        self.assertEqual(2, len(report.of("blind", ERROR)))

    def test_a_step_executed_again_after_its_result_landed(self):
        def fasten_again(log):
            command = {**first(log, kind="CMD", robot="MF", step=5, task_run="MF-2#1"), "cmd_id": "MF-9999", "t": 60.0}
            log.append(command)

        def robot_runs_it(records):
            received = {**first(records, kind="CMD_RECEIVED", robot="MF", skill="fasten.torque"), "cmd_id": "MF-9999",
                        "t": 60.1}
            records.insert(len(records) - 1, received)
        self.assertWrong(rescore("s4c_fasten_done", fasten_again, robot_runs_it), "execution")

    def test_an_operator_check_that_passed_while_the_label_was_still_lifted(self):
        def not_pressed(records):
            end = first(records, kind="OPERATOR", phase="teleop_end")
            end["changes"] = [c for c in end["changes"] if c["subject"] != "label_17"]
        report = rescore("s6_success_not_observed", change_truth=not_pressed)
        self.assertWrong(report, "operator")
        self.assertWrong(report, "replay")  # the changes no longer add up to FINAL

    def test_a_link_declared_down_that_never_dropped(self):
        def false_alarm(log):
            log.insert(40, {"t": 10.0, "seq": -1, "robot": "RT", "kind": "LINK", "state": "DOWN", "missed": 3,
                            "last_rx": 8.4, "last_sent": 8.3})
        self.assertWrong(rescore("s1_normal", false_alarm), "link")

    def test_evidence_older_than_the_response(self):
        def stale(log):
            verdict = first(log, kind="VERDICT", scope="step")
            verdict["evidence"][0]["readings"][0]["t"] = verdict["since"] - 0.5
        self.assertWrong(rescore("s1_normal", stale), "freshness")

    def test_a_resume_check_that_passed_on_a_false_start_condition(self):
        def wrong_step(log):
            first(log, kind="ACTION", action="RESUME", robot="MF")["step"] = 5  # S4's start: torque below minimum
        self.assertWrong(rescore("s4c_fasten_done", wrong_step), "resume")


if __name__ == "__main__":
    unittest.main()
