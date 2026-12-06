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
        for check in ("replay", "verdict", "task", "decision", "resume", "operator", "execution", "link", "since",
                      "rules", "blind", "final", "freshness", "evidence"):
            self.assertTrue(report.of(check), check)

    def test_the_normal_run_has_37_step_and_12_task_verdicts_all_right(self):
        report = result("s1_normal").audit
        self.assertEqual((37, {OK}), (len(report.of("verdict")), {f.result for f in report.of("verdict")}))
        self.assertEqual((12, {OK}), (len(report.of("task")), {f.result for f in report.of("task")}))
        self.assertEqual(12, len(report.of("final", OK)))

    def test_each_unknown_was_justified_and_the_work_was_in_fact_done(self):
        for name, robot, step, why in (("x1_torque_at_boundary", "MF", "MF-2#1 5/6", "[1.078, 1.088]가 기준 1.08에 걸침"),
                                       ("x5_view_stays_blocked", "LG", "LG-3#1 3/3", "가려짐"),
                                       ("x7_operator_contention", "MF", "MF-2#1 5/6", "가려짐")):
            [unknown] = result(name).audit.of("verdict", ABSTAINED)
            self.assertEqual((robot, "DONE"), (unknown.robot, unknown.truth), name)
            self.assertTrue(unknown.what.startswith(step), name)
            self.assertIn(why, unknown.why, name)
        self.assertIn("관측값 1.083 ± 0.005", result("x1_torque_at_boundary").audit.of("verdict", ABSTAINED)[0].why)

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
        def claim_done(log):  # rule, name and outcome agree with each other; the outcome is wrong
            first(log, kind="VERDICT", rule="V4").update(rule="V3", verdict="FAILURE_NOT_OBSERVED", outcome="DONE")
        report = rescore("s2_confirmed_failure", claim_done)
        self.assertWrong(report, "verdict")
        self.assertEqual("RETRYABLE", report.of("verdict", ERROR)[0].truth)

    def test_an_unknown_where_the_cameras_saw_everything(self):
        def claim_unknown(log):
            first(log, kind="VERDICT", scope="step").update(rule="V7", verdict="SUCCESS_UNVERIFIED", outcome="UNCLEAR")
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


class RuleTableTest(unittest.TestCase):
    """The audit recomputes the verdict and action tables: a wrong rule is caught even when the
    outcome is right (docs/decisions.md D-45)."""

    def wrong(self, name, change, check="verdict"):
        report = rescore(name, change)
        found = report.of(check, ERROR)
        self.assertEqual(1, len(found), [f for f in report.findings if f.result != OK])
        return found[0]

    def test_the_audit_tables_are_the_orchestrators_tables(self):
        from fleet.audit import rules
        from fleet.orchestrator import verifier

        for (status, outcome), rule in rules.VERDICTS.items():
            verdict = verifier.verdict_for(status, verifier.Outcome(outcome))
            self.assertEqual((rule, rules.NAMES[rule]), (verdict.rule, verdict.name))
        self.assertEqual(len(rules.VERDICTS), len(verifier.Outcome) * 2)
        for verdict in (verifier.T1, verifier.T2, verifier.T3):
            self.assertEqual(verdict.name, rules.NAMES[verdict.rule])
        for outcome in verifier.Outcome:
            for rerun in ("SAFE", "VERIFY_FIRST", "NEVER_BLIND"):
                for left in (0, 1, 2):
                    mine, theirs = rules.step_decision(outcome.value, rerun, left), verifier.decide(outcome, rerun, left)
                    self.assertEqual((theirs.rule, theirs.priority), (mine[0], mine[2]), (outcome, rerun, left))
        self.assertEqual(("A7", "P1"), (rules.task_decision("T3")[0], verifier.TASK_ESCALATION.priority))

    def test_a_rule_that_does_not_follow_from_the_response_and_outcome(self):
        def v2_for_a_failed_grasp(log):  # FAILED + RETRYABLE is V4, whatever the outcome says
            first(log, kind="VERDICT", rule="V4").update(rule="V2", verdict="SUCCESS_NOT_OBSERVED")
        finding = self.wrong("s2_confirmed_failure", v2_for_a_failed_grasp)
        self.assertIn("판정표로 V4", finding.why)

    def test_a_name_that_does_not_belong_to_its_rule(self):
        def renamed(log):
            first(log, kind="VERDICT", rule="V1")["verdict"] = "CONFIRMED_FAILURE"
        self.assertIn("V1의 이름은 CONFIRMED_SUCCESS", self.wrong("s1_normal", renamed).why)

    def test_a_response_the_robot_never_sent(self):
        def failed(log):  # V3 is right for FAILED + DONE, but the robot reported SUCCEEDED
            first(log, kind="VERDICT", rule="V1").update(response="FAILED", rule="V3", verdict="FAILURE_NOT_OBSERVED")
        self.assertIn("로봇이 보낸 최종 응답은 SUCCEEDED", self.wrong("s1_normal", failed).why)

    def test_a_task_rule_outside_the_table_when_the_success_condition_was_false(self):
        def towel_never_shelved(records):  # the towel stays in the hand: HT-2's success is false at 20.6 s
            effect = first(records, kind="EFFECT", cmd_id="HT-0003")
            effect["changes"] = [c for c in effect["changes"] if c["subject"] != "towel_3"]

        for rule, name, result in (("T2", "TASK_NOT_MET", OK), ("T7", "TASK_NOT_MET", ERROR),
                                   ("T2", "TASK_SUCCESS", ERROR), ("T1", "TASK_SUCCESS", ERROR)):
            def claim(log, rule=rule, name=name):
                first(log, kind="VERDICT", scope="task", task_run="HT-2#1").update(rule=rule, verdict=name)
            report = rescore("s1_normal", claim, towel_never_shelved)
            [finding] = [f for f in report.of("task") if f.what == "HT-2#1 작업"]
            self.assertEqual((result, "성공 조건 거짓"), (finding.result, finding.truth), (rule, name))

    def test_a_follow_up_action_outside_the_action_table(self):
        def a5_for_a_grasp(log):  # RETRYABLE with retries left is A2; A5 is for UNCLEAR on SAFE skills
            first(log, kind="ACTION", action="RETRY", rule="A2")["rule"] = "A5"
        self.assertIn("조치표로는 A2 RETRY", self.wrong("s2_confirmed_failure", a5_for_a_grasp, "decision").why)

    def test_a_ticket_with_the_wrong_priority(self):
        def p2_for_a_changed_label(log):  # CHANGED → A4 → P1: the target is no longer in its before-step state
            first(log, kind="TICKET", ticket="TK-001")["priority"] = "P2"
        finding = self.wrong("s6_success_not_observed", p2_for_a_changed_label, "decision")
        self.assertIn("티켓 우선순위는 P1", finding.why)

    def test_a_retry_with_the_wrong_variant(self):
        def same_grasp_again(log):
            first(log, kind="CMD", robot="RT", attempt=2)["variant"] = None
        self.assertIn("변형 alt_grasp", self.wrong("s2_confirmed_failure", same_grasp_again, "decision").why)


class EvidenceTest(unittest.TestCase):
    """Logged readings are checked against the hidden state, and an unknown from a measurement is
    judged from the reading's own error interval (docs/decisions.md D-46)."""

    def test_a_reading_that_disagrees_with_the_hidden_state(self):
        def wrong_place(log):
            first(log, kind="VERDICT", scope="step")["evidence"][0]["readings"][0]["value"] = "linen_bin_1"
        report = rescore("s1_normal", wrong_place)
        [finding] = report.of("evidence", ERROR)
        self.assertIn("참값은", finding.why)

    def test_an_item_its_readings_do_not_support(self):
        def overclaim(log):  # 1.083 ± 0.005 straddles 1.08: the post item cannot be TRUE
            verdict = first(log, kind="VERDICT", rule="V7")
            verdict["evidence"][0].update(result="TRUE", cause="")
        report = rescore("x1_torque_at_boundary", overclaim)
        self.assertIn("관측값과 그 오차로는 모름인데 참으로 기록", report.of("evidence", ERROR)[0].why)

    def test_an_unknown_is_wrong_when_the_logged_reading_cleared_the_bound(self):
        """True value 1.087 is within twice the error of 1.08, so the old allowance would excuse the
        unknown. The reading 1.091 ± 0.005 = [1.086, 1.096] clears the bound: it could be decided."""
        def nearer(records):
            effect = first(records, kind="EFFECT", cmd_id="MF-0005")
            [*_, torque] = [c for c in effect["changes"] if c["field"] == "torque_nm"]
            torque["to"] = 1.087

        def reading(log):
            for item in first(log, kind="VERDICT", rule="V7")["evidence"] + first(log, kind="VERDICT", rule="V7")["pre"]:
                for r in item["readings"]:
                    if r["field"] == "torque_nm":
                        r["value"] = 1.091
        report = rescore("x1_torque_at_boundary", reading, nearer)
        [verdict] = [f for f in report.of("verdict") if f.what.startswith("MF-2#1 5/6")]
        self.assertEqual(ERROR, verdict.result)
        self.assertIn("판정할 수 있었음", verdict.why)
        self.assertEqual(2, len(report.of("evidence", ERROR)))  # the post and pre torque items should have been decided

    def test_without_a_logged_reading_the_audit_falls_back_to_the_conservative_allowance(self):
        def no_reading(log):
            verdict = first(log, kind="VERDICT", rule="V7")
            for item in verdict["evidence"] + verdict["pre"]:
                if "torque_nm" in item["check"]:
                    item["readings"] = []
        report = rescore("x1_torque_at_boundary", no_reading)
        [verdict] = [f for f in report.of("verdict") if f.what.startswith("MF-2#1 5/6")]
        self.assertEqual(ABSTAINED, verdict.result)
        self.assertIn("보수적 허용 범위", verdict.why)
        self.assertIn("판단에 쓴 관측값이 빠짐", report.of("evidence", ERROR)[0].why)

    def test_a_hidden_claim_without_an_occlusion(self):
        def never_hidden(records):
            records[:] = [r for r in records if r["kind"] != "OCCLUSION"]
        report = rescore("s4c_fasten_done", change_truth=never_hidden)
        [finding] = report.of("evidence", ERROR)
        self.assertIn("가려졌다고 기록했지만", finding.why)
        self.assertTrue(finding.what.startswith("ACTION MF-2#1 bracket_1.S4 is seated"))




class BaselineTest(unittest.TestCase):
    """The since of every claim is recomputed from the truth record, not taken from the log
    (docs/decisions.md D-54): a since moved into the past is caught even when the readings agree."""

    def only_error(self, report, check):
        errors = [f for f in report.findings if f.result == ERROR]
        self.assertEqual([check], [f.check for f in errors], errors)
        return errors[0]

    def moved(self, name, pick, since):
        def change(log):
            pick(log)["since"] = since
        return rescore(name, change)

    def test_the_recomputed_baseline_is_the_logged_one_in_every_scenario(self):
        from fleet.audit.clock import Baselines, claims
        from fleet.audit.hidden import Links
        from fleet.protocol import ticks

        for name in ALL:
            clock = Baselines(events(name), truth(name), SITE, Links(truth(name)))
            for e in claims(events(name)):
                self.assertEqual(ticks(e["since"]), clock.required(e)[0], (name, e["kind"], e["t"], e["robot"]))

    def test_a_since_before_the_response_lets_old_evidence_in_unless_recomputed(self):
        def earlier(log):  # HT-2#1 pick: response at 5.1 s; the towel was in hand from 3.6 s
            verdict = first(log, kind="VERDICT", cmd_id="HT-0001")
            verdict["since"] = 4.0
            for item in verdict["evidence"]:
                for reading in item["readings"]:
                    reading["t"] = 4.0  # sampled before the robot said it was done, but true at the time
        report = rescore("s1_normal", earlier)
        self.assertEqual([OK], [f.result for f in report.of("freshness")])  # the logged since alone would pass it
        self.assertEqual([OK], [f.result for f in report.of("evidence")])
        finding = self.only_error(report, "since")
        self.assertEqual(("since 4.0초", "최소 5.1초"), (finding.claim, finding.truth))
        self.assertIn("로봇 응답 HT-0001 (5.1초)", finding.why)

    def test_a_resume_check_before_the_reconnection_heartbeat(self):
        report = self.moved("x3_command_lost", lambda log: first(log, kind="ACTION", action="RESUME", robot="RT"), 26.0)
        self.assertIn("재연결 하트비트 (보낸 시각 27.5초)", self.only_error(report, "since").why)

    def test_a_verdict_before_the_clear_view_finished(self):
        def after_reconnection(log):  # MF-2#1 S4: judged again after the clear view, not just after the link
            return next(e for e in log if e["kind"] == "VERDICT" and e.get("cmd_id") == "MF-0005" and e["t"] > 40)
        finding = self.only_error(self.moved("s4c_fasten_done", after_reconnection, 40.0), "since")
        self.assertIn("시야 확보 응답 MF-0006 (41.9초)", finding.why)

    def test_an_operator_check_before_the_operators_report(self):
        report = self.moved("s6_success_not_observed", lambda log: first(log, kind="ACTION", action="OPERATOR_CONFIRMED"), 30.0)
        self.assertIn("조작자 보고 TK-001 (36.7초)", self.only_error(report, "since").why)

    def test_a_resume_check_before_the_put_off_tasks_response(self):
        report = self.moved("s5_concurrent", lambda log: first(log, kind="ACTION", action="RESUME", robot="HT"), 30.0)
        self.assertIn("미룬 작업 HT-1#1의 응답 HT-0005 (35.2초)", self.only_error(report, "since").why)

    def test_the_reconnection_heartbeat_comes_from_the_real_link_not_the_log(self):
        def wrong_heartbeat(log):
            first(log, kind="LINK", robot="MF", state="UP", first=False)["sent"] = 38.0
        report = rescore("s4c_fasten_done", wrong_heartbeat)
        self.assertEqual("UP 39.6초 (하트비트 39.5초)", self.only_error(report, "link").truth)
        self.assertEqual([OK], [f.result for f in report.of("since")])  # the baseline did not use the logged value


if __name__ == "__main__":
    unittest.main()
