"""Stage 5 end to end: concurrent operation, the operator desk and resume after the operator
(docs/stage-5.md, 검증)."""

import unittest

from tests.scenario_runs import ALL, SCENARIOS, _TMP, actions, of, result, truth

S5, X7 = "s5_concurrent", "x7_operator_contention"


def done(name):
    return sum(len(loop.done) for loop in result(name).orchestrator.loops.values())


def dispatch_at(name, t):
    [event] = [e for e in of(name, "DISPATCH") if e["t"] == t]
    return {row["robot"]: row for row in event["fleet"]}


def decisions(rows):
    return {robot: (row["decision"], row["rule"]) for robot, row in rows.items()}


def teleops(name):
    """(robot, ticket, start, end) for every teleoperation, from the executor's truth."""
    records = [r for r in truth(name) if r["kind"] == "OPERATOR"]
    starts = {r["ticket"]: r["t"] for r in records if r["phase"] == "teleop_start"}
    return [(r["robot"], r["ticket"], starts[r["ticket"]], r["t"]) for r in records if r["phase"] == "teleop_end"]


class ConcurrentExceptionsTest(unittest.TestCase):
    """1. S5: HT's confirmed failure while MF's link is down; each robot is kept, held or reassigned."""

    def test_the_confirmed_failure_happens_while_another_robot_is_unreachable(self):
        [first] = [v for v in of(S5, "VERDICT", "HT") if v["rule"] == "V4" and v["attempt"] == 1]
        [down] = of(S5, "LINK", "MF", state="DOWN")
        [up] = [e for e in of(S5, "LINK", "MF", state="UP") if not e["first"]]
        self.assertTrue(down["t"] < first["t"] < up["t"])
        rows = dispatch_at(S5, first["t"])
        self.assertEqual({"HT": ("유지", "K1"), "LG": ("유지", "K1"), "MF": ("보류", "H1"), "RT": ("유지", "K1")},
                         decisions(rows))
        self.assertIn("재시도 2/2", rows["HT"]["reason"])
        self.assertIn("조작자 대기열에 올리지 않음", rows["MF"]["reason"])

    def test_the_exhausted_retry_puts_the_task_off_and_an_independent_task_runs_first(self):
        [ticket] = result(S5).orchestrator.tickets
        self.assertEqual(("HT", "P2", "HT-1#1", 1, "pick.bimanual", "step_post"),
                         (ticket["robot"], ticket["priority"], ticket["task_run"], ticket["step"], ticket["skill"],
                          ticket["goal_kind"]))
        [escalation] = actions(S5, "HT", "ESCALATE")
        [defer] = actions(S5, "HT", "DEFER")
        self.assertEqual(("A3", "R1", escalation["t"]), (escalation["rule"], defer["rule"], defer["t"]))
        rows = dispatch_at(S5, escalation["t"])
        self.assertEqual({"HT": ("재배정", "R1"), "LG": ("유지", "K1"), "MF": ("보류", "H1"), "RT": ("유지", "K1")},
                         decisions(rows))
        self.assertEqual("HT-3#1", rows["HT"]["task_run"])
        self.assertEqual(["HT-2#1", "HT-1#1", "HT-3#1"], [e["task_run"] for e in of(S5, "TASK", "HT")])
        [first] = [c for c in of(S5, "CMD", "HT", task_run="HT-3#1")][:1]
        [gate] = [a for a in actions(S5, "HT", "RESUME") if defer["t"] <= a["t"] <= first["t"]]
        self.assertEqual("A8", gate["rule"])  # the independent task's start condition is checked first

    def test_the_put_off_task_goes_to_the_operator_at_the_next_task_boundary(self):
        [boundary] = [a for a in actions(S5, "HT", "TASK_DONE") if a["task_run"] == "HT-3#1"]
        [hand_over] = actions(S5, "HT", "HAND_OVER")
        [assigned] = of(S5, "OPERATOR", "HT", status="ASSIGNED")
        self.assertEqual((boundary["t"], boundary["t"]), (hand_over["t"], assigned["t"]))
        self.assertEqual(("재배정", "R2"), decisions(dispatch_at(S5, assigned["t"]))["HT"])
        commands = [(c["step"], c["skill"], c["attempt"]) for c in of(S5, "CMD", "HT", task_run="HT-1#1")]
        self.assertEqual([(1, "pick.bimanual", 1), (1, "pick.bimanual", 2), (2, "transport", 1), (3, "place", 1)],
                         commands)  # the operator did step 1; the robot resumed from step 2

    def test_the_unreachable_robot_reconciles_on_its_own_and_every_task_is_done(self):
        self.assertEqual([], of(S5, "OPERATOR", "MF") + of(S5, "TICKET", "MF"))
        self.assertEqual(["J3"], [a["rule"] for a in actions(S5, "MF") if a["rule"] in ("J1", "J2", "J3")])
        self.assertEqual(12, done(S5))
        self.assertEqual({"IDLE"}, {loop.mode.value for loop in result(S5).orchestrator.loops.values()})


class OneOperatorTest(unittest.TestCase):
    """2. One ticket at a time; no command reaches a teleoperated robot; no assignment over a dead link."""

    def test_the_operator_works_one_ticket_at_a_time(self):
        for name in ALL:
            active = None
            for e in of(name, "OPERATOR"):
                if e["status"] == "ASSIGNED":
                    self.assertIsNone(active, (name, e["ticket"]))
                    active = e["ticket"]
                elif e["status"] in ("DONE", "UNABLE"):
                    self.assertEqual(active, e["ticket"], name)
                    active = None
            self.assertIsNone(active, name)
            spans = sorted((start, end) for _, _, start, end in teleops(name))
            for (_, end), (start, _) in zip(spans, spans[1:]):
                self.assertLessEqual(end, start, name)

    def test_no_command_reaches_a_robot_while_it_is_teleoperated(self):
        checked = 0
        for name in ALL:
            for robot, ticket, start, end in teleops(name):
                [assigned] = of(name, "OPERATOR", robot, ticket=ticket, status="ASSIGNED")
                [reported] = of(name, "OPERATOR", robot, ticket=ticket, status="DONE")
                self.assertEqual([], [c for c in of(name, "CMD", robot) if assigned["t"] <= c["t"] <= reported["t"]])
                self.assertEqual([], [r for r in truth(name) if r["kind"] == "CMD_RECEIVED" and r["robot"] == robot
                                      and start <= r["t"] <= end], (name, ticket))
                checked += 1
        self.assertEqual(6, checked)  # S5, S6, X1, X5 and both X7 tickets

    def test_tickets_are_assigned_only_over_a_live_link(self):
        for name in ALL:
            for e in of(name, "OPERATOR", status="ASSIGNED"):
                changes = [link for link in of(name, "LINK", e["robot"]) if link["t"] <= e["t"]]
                self.assertEqual("UP", changes[-1]["state"], (name, e["ticket"]))


class OperatorContentionTest(unittest.TestCase):
    """3. X7: the P1 ticket goes first; HT waits for the operator at its task boundary, nothing is preempted."""

    def test_the_p1_ticket_is_served_before_the_p2_ticket_opened_earlier(self):
        tickets = {t["robot"]: t for t in result(X7).orchestrator.tickets}
        self.assertEqual(("P2", "P1"), (tickets["HT"]["priority"], tickets["MF"]["priority"]))
        self.assertLess(tickets["HT"]["opened"], tickets["MF"]["opened"])
        assigned = [(e["robot"], e["ticket"]) for e in of(X7, "OPERATOR", status="ASSIGNED")]
        self.assertEqual([("MF", tickets["MF"]["ticket"]), ("HT", tickets["HT"]["ticket"])], assigned)

    def test_the_robot_at_its_task_boundary_waits_until_the_operator_is_free(self):
        [hand_over] = actions(X7, "HT", "HAND_OVER")
        [mf_done] = of(X7, "OPERATOR", "MF", status="DONE")
        [ht_assigned] = of(X7, "OPERATOR", "HT", status="ASSIGNED")
        self.assertLess(hand_over["t"], mf_done["t"])
        self.assertEqual(mf_done["t"], ht_assigned["t"])  # handed over as soon as the operator is free
        rows = dispatch_at(X7, hand_over["t"])
        self.assertEqual({"HT": ("보류", "H2"), "MF": ("재배정", "R2")}, {r: decisions(rows)[r] for r in ("HT", "MF")})
        self.assertIn("대기열 1/1", rows["HT"]["reason"])
        waiting = [e for e in of(X7, "DISPATCH") if hand_over["t"] <= e["t"] < ht_assigned["t"]]
        self.assertTrue(all(row["rule"] == "H2" for e in waiting for row in e["fleet"] if row["robot"] == "HT"))
        self.assertEqual(12, done(X7))


class ResumeAfterOperatorTest(unittest.TestCase):
    """4. After the operator's DONE: O2 from later observations, then A8 before the next task command."""

    def test_o2_then_a8_with_evidence_sampled_after_the_report(self):
        checked = 0
        for name in ALL:
            for report in of(name, "OPERATOR", status="DONE"):
                robot = report["robot"]
                confirmed = next(a for a in actions(name, robot) if a["t"] >= report["t"] and a["rule"] in ("O2", "O3"))
                self.assertEqual(("O2", "OPERATOR_CONFIRMED"), (confirmed["rule"], confirmed["action"]), name)
                command = next(c for c in of(name, "CMD", robot) if c["t"] >= confirmed["t"] and c["purpose"] == "step")
                resume = [a for a in actions(name, robot, "RESUME") if confirmed["t"] <= a["t"] <= command["t"]]
                self.assertEqual(["A8"], [a["rule"] for a in resume], name)
                for item in confirmed["evidence"] + resume[0]["evidence"]:
                    self.assertEqual("TRUE", item["result"], (name, item["check"]))
                    for reading in item["readings"]:
                        self.assertGreaterEqual(reading["t"], report["sent"], (name, reading))
                checked += 1
        self.assertEqual(6, checked)


class LostClearViewTest(unittest.TestCase):
    """5. A lost clear-view command is resent at once under its own (empty) start condition."""

    NAME = "x6_clear_view_lost"

    def test_the_lost_clear_view_is_resent_with_the_same_cmd_id_without_a_task_resume_check(self):
        clears = [c for c in of(self.NAME, "CMD", "MF") if c["purpose"] == "clear_view"]
        self.assertEqual(2, len(clears))
        self.assertEqual(clears[0]["cmd_id"], clears[1]["cmd_id"])
        self.assertEqual([False, True], [c["resend"] for c in clears])
        [entry] = [e for e in of(self.NAME, "JOURNAL", "MF") if e["cmd_id"] == clears[0]["cmd_id"]]
        self.assertEqual("NOT_RECEIVED", entry["status"])
        between = [a for a in actions(self.NAME, "MF") if entry["t"] <= a["t"] <= clears[1]["t"]]
        self.assertEqual(["J1"], [a["rule"] for a in between])  # no A8 or A9 before the resend
        runs = [r for r in truth(self.NAME) if r["kind"] == "CMD_RECEIVED" and r["cmd_id"] == clears[0]["cmd_id"]]
        self.assertEqual(1, len(runs))

    def test_the_step_is_then_judged_from_its_stored_response_and_fresh_observations(self):
        [verdict] = [v for v in of(self.NAME, "VERDICT", "MF") if v.get("step") == 5 and v["t"] > 40]
        self.assertEqual(("V1", "SUCCEEDED"), (verdict["rule"], verdict["response"]))
        self.assertEqual([], actions(self.NAME, "MF", "ESCALATE"))
        self.assertEqual(12, done(self.NAME))


class TicketsResolvedTest(unittest.TestCase):
    """6. S6, X1, X5: ticket → teleoperation → O2 → resume; the robot never re-runs the escalated step."""

    CASES = (("s6_success_not_observed", "RT", "RT-3#1", 2, "A4"),
             ("x1_torque_at_boundary", "MF", "MF-2#1", 5, "A6"),
             ("x5_view_stays_blocked", "LG", "LG-3#1", 3, "A6"))

    def test_each_ticket_is_resolved_by_the_operator_and_confirmed_by_observation(self):
        for name, robot, task_run, step, rule in self.CASES:
            [ticket] = result(name).orchestrator.tickets
            self.assertEqual((robot, task_run, step, "P1"),
                             (ticket["robot"], ticket["task_run"], ticket["step"], ticket["priority"]), name)
            self.assertEqual([rule], [a["rule"] for a in actions(name, robot, "ESCALATE")], name)
            self.assertEqual(["ASSIGNED", "STARTED", "DONE"], [e["status"] for e in of(name, "OPERATOR", robot)], name)
            self.assertEqual(["O2"], [a["rule"] for a in actions(name, robot, "OPERATOR_CONFIRMED")], name)
            sent = [c for c in of(name, "CMD", robot, task_run=task_run) if c["step"] == step and c["purpose"] == "step"]
            self.assertEqual(1, len(sent), name)  # not re-run by the robot
            self.assertEqual(12, done(name), name)


class DispatchRecordTest(unittest.TestCase):
    """7. Every fleet-affecting tick has one DISPATCH with all four robots; runs stay reproducible."""

    def test_each_link_change_unconfirmed_verdict_and_ticket_has_a_dispatch(self):
        for name in ALL:
            times = {e["t"] for e in of(name, "DISPATCH")}
            triggers = [e for e in of(name, "LINK") if not e.get("first")]
            triggers += [v for v in of(name, "VERDICT") if v["rule"] not in ("V1", "V3", "T1")]
            triggers += of(name, "TICKET") + of(name, "OPERATOR", status="ASSIGNED") + of(name, "OPERATOR", status="DONE")
            for e in triggers:
                self.assertIn(e["t"], times, (name, e["kind"], e["robot"]))
            for e in of(name, "DISPATCH"):
                self.assertEqual("--", e["robot"])
                self.assertEqual(["HT", "LG", "MF", "RT"], [row["robot"] for row in e["fleet"]], name)
                self.assertTrue(e["causes"], name)

    def test_a_normal_run_has_no_dispatch(self):
        self.assertEqual([], of("s1_normal", "DISPATCH"))

    def test_a_concurrent_scenario_is_reproducible(self):
        from fleet.run import run

        again = run(SCENARIOS / f"{S5}.toml", f"{_TMP.name}/{S5}_again")
        self.assertEqual(result(S5).hashes, again.hashes)


if __name__ == "__main__":
    unittest.main()
