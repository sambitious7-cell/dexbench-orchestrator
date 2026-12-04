"""Stage 4 end to end: link loss, reconciliation and resume (docs/stage-4.md, 검증)."""

import unittest

from tests.scenario_runs import ALL, actions, event_lines, events, of, result, truth

PAIRS = (("s4a_stack_done", "s4b_stack_not_done", "LG"), ("s4c_fasten_done", "s4d_fasten_not_done", "MF"))
OUTAGES = (("s4a_stack_done", "LG"), ("s4b_stack_not_done", "LG"), ("s4c_fasten_done", "MF"),
           ("s4d_fasten_not_done", "MF"), ("x3_command_lost", "RT"), ("x4_reconnect_while_running", "HT"))


def reconnect(name, robot):
    [up] = [e for e in of(name, "LINK", robot, state="UP") if not e["first"]]
    return up


class SameFaultConditionTest(unittest.TestCase):
    """1. The pair's orchestrator logs agree byte for byte until the robot's journal answer."""

    def test_event_logs_are_identical_until_the_journal_answer(self):
        for done, not_done, robot in PAIRS:
            a, b = event_lines(done), event_lines(not_done)
            split = next(i for i, (x, y) in enumerate(zip(a, b)) if x != y)
            shared = events(done)[:split]
            self.assertEqual(("JOURNAL", robot), (events(done)[split]["kind"], events(done)[split]["robot"]), done)
            kinds = [(e["kind"], e.get("missed"), e.get("state")) for e in shared if e["robot"] == robot
                     and e["kind"] in ("HB_MISS", "LINK", "QUERY") and not e.get("first")]
            self.assertEqual([("HB_MISS", 1, None), ("HB_MISS", 2, None), ("HB_MISS", 3, None),
                              ("LINK", 3, "DOWN"), ("LINK", None, "UP"), ("QUERY", None, None)], kinds, done)

    def test_the_hidden_worlds_part_during_the_outage(self):
        for done, not_done, robot in PAIRS:
            pairs = list(zip(truth(done)[1:], truth(not_done)[1:]))  # skip INIT, which holds the fault settings
            first = next(x for x, y in pairs if x != y)
            [cut] = [r for r in truth(done) if r["kind"] == "LINK" and not r["up"]]
            self.assertIn(first["kind"], ("FAULT", "EFFECT"), done)
            self.assertLess(cut["t"], first["t"], done)  # the link was already down
            self.assertLess(first["t"], reconnect(done, robot)["t"], done)  # and the orchestrator had not heard back
            self.assertEqual(reconnect(done, robot)["t"], reconnect(not_done, robot)["t"])


class LinkTimingTest(unittest.TestCase):
    """2. Misses at last receipt + 0.6, 1.1, 1.6 s and DOWN at + 1.6 s; no false DOWN at start."""

    def test_misses_and_down_follow_the_last_received_heartbeat(self):
        checked = 0
        for name in ALL:
            for down in of(name, "LINK", state="DOWN"):
                r = down["last_rx"]
                misses = [m["t"] for m in of(name, "HB_MISS", down["robot"]) if m["last_rx"] == r]
                self.assertEqual([round(r + d, 1) for d in (0.6, 1.1, 1.6)], misses, name)
                self.assertEqual(round(r + 1.6, 1), down["t"], name)
                self.assertEqual(round(r - 0.1, 1), down["last_sent"], name)  # the robot made it one latency earlier
                checked += 1
        self.assertGreaterEqual(checked, len(OUTAGES))

    def test_every_link_comes_up_on_its_first_heartbeat_and_never_drops_without_a_cut(self):
        for name in ALL:
            first = [e for e in of(name, "LINK", state="UP") if e["first"]]
            self.assertEqual([(0.1, r) for r in ("HT", "LG", "MF", "RT")], [(e["t"], e["robot"]) for e in first], name)
            cut = any(r["kind"] == "LINK" and not r["up"] for r in truth(name))
            if not cut:
                self.assertEqual([], of(name, "LINK", state="DOWN") + of(name, "HB_MISS"), name)


class JournalBranchTest(unittest.TestCase):
    """3·4. One branch per journal state; the journal carries no world data."""

    def rule(self, name, robot):
        [query] = of(name, "QUERY", robot)
        [entry] = of(name, "JOURNAL", robot)
        follow = [a for a in actions(name, robot) if a["rule"] in ("J1", "J2", "J3")]
        return query["cmd_id"], entry, follow

    def test_not_received_resends_the_same_cmd_id_once_and_it_runs_once(self):
        cmd_id, entry, [follow] = self.rule("x3_command_lost", "RT")
        self.assertEqual(("NOT_RECEIVED", "J1", "RESEND"), (entry["status"], follow["rule"], follow["action"]))
        sends = of("x3_command_lost", "CMD", "RT", cmd_id=cmd_id)
        self.assertEqual([False, True], [c["resend"] for c in sends])
        runs = [r for r in truth("x3_command_lost") if r["kind"] == "CMD_RECEIVED" and r["cmd_id"] == cmd_id]
        self.assertEqual(1, len(runs))
        self.assertEqual(["Command"], [d["message"] for d in truth("x3_command_lost") if d["kind"] == "DROP"])

    def test_running_waits_for_the_final_response_without_resending(self):
        cmd_id, entry, [follow] = self.rule("x4_reconnect_while_running", "HT")
        self.assertEqual(("RUNNING", "J2"), (entry["status"], follow["rule"]))
        self.assertEqual(1, len(of("x4_reconnect_while_running", "CMD", "HT", cmd_id=cmd_id)))
        final = of("x4_reconnect_while_running", "RESP", "HT", cmd_id=cmd_id, status="SUCCEEDED")
        self.assertEqual(1, len(final))
        self.assertGreater(final[0]["t"], entry["t"])
        self.assertEqual(["V1"], [v["rule"] for v in of("x4_reconnect_while_running", "VERDICT", "HT", cmd_id=cmd_id)])

    def test_a_finished_command_uses_the_stored_response_and_is_not_resent(self):
        for name, robot in OUTAGES[:4]:
            cmd_id, entry, [follow] = self.rule(name, robot)
            self.assertEqual("J3", follow["rule"], name)
            self.assertIn(entry["status"], ("SUCCEEDED", "FAILED"))
            self.assertEqual(entry["status"], entry["response"]["status"])
            self.assertEqual(1, len(of(name, "CMD", robot, cmd_id=cmd_id)), name)

    def test_journal_entries_carry_no_world_changes_or_measurements(self):
        for name, robot in OUTAGES:
            for entry in of(name, "JOURNAL", robot):
                self.assertEqual({"t", "seq", "robot", "kind", "cmd_id", "status", "sent", "response", "stale"}, set(entry))
                if entry["response"]:
                    self.assertEqual({"status", "reason", "signals", "sent"}, set(entry["response"]), name)
                    self.assertEqual({"gripper"}, set(entry["response"]["signals"]), name)  # no torque_nm, no changes


class ClearViewTest(unittest.TestCase):
    """5. Evidence after a clear view is sampled after it; a view that stays blocked stays UNKNOWN."""

    def test_after_a_clear_view_the_verdict_uses_only_later_observations(self):
        for name, robot in (("s4a_stack_done", "LG"), ("s4b_stack_not_done", "LG"), ("s4c_fasten_done", "MF"),
                            ("x5_view_stays_blocked", "LG")):
            [clear] = [c for c in of(name, "CMD", robot) if c["purpose"] == "clear_view"]
            [cleared] = of(name, "RESP", robot, cmd_id=clear["cmd_id"], status="SUCCEEDED")
            verdict = [v for v in of(name, "VERDICT", robot) if v["scope"] == "step" and v["t"] > cleared["t"]][0]
            self.assertGreaterEqual(verdict["since"], cleared["sent"], name)
            for item in verdict["evidence"] + verdict["pre"]:
                for reading in item["readings"]:
                    self.assertGreaterEqual(reading["t"], cleared["sent"], (name, reading))

    def test_a_view_that_stays_blocked_is_unknown_not_false(self):
        name = "x5_view_stays_blocked"
        [verdict] = [v for v in of(name, "VERDICT", "LG") if v.get("skill") == "stack"]
        self.assertEqual(("V7", "UNCLEAR"), (verdict["rule"], verdict["outcome"]))
        pose = [c for c in verdict["evidence"] if c["check"].startswith("pose(box_33)")][0]
        self.assertEqual(("UNKNOWN", "hidden"), (pose["result"], pose["cause"]))
        [escalation] = actions(name, "LG", "ESCALATE")
        self.assertEqual("A6", escalation["rule"])
        stacks = [c for c in of(name, "CMD", "LG") if c["skill"] == "stack"]
        self.assertEqual(1, len(stacks))  # not stacked again


class NoDoubleExecutionTest(unittest.TestCase):
    """6. No scenario makes the executor run a cmd_id twice."""

    def test_every_cmd_id_runs_at_most_once(self):
        for name in ALL:
            received = [r["cmd_id"] for r in truth(name) if r["kind"] == "CMD_RECEIVED"]
            self.assertEqual(len(received), len(set(received)), name)


class ResumeCheckTest(unittest.TestCase):
    """7. After an outage the first task command waits for its start condition, from fresh observations."""

    def test_the_first_task_command_after_reconnection_follows_a_resume(self):
        for name, robot in OUTAGES:
            up = reconnect(name, robot)
            command = [c for c in of(name, "CMD", robot) if c["t"] >= up["t"] and c["purpose"] == "step"][0]
            resume = [a for a in actions(name, robot, "RESUME") if a["t"] >= up["t"]][0]
            self.assertEqual(("A8", command["t"]), (resume["rule"], resume["t"]), name)
            for item in resume["evidence"]:
                self.assertEqual("TRUE", item["result"])
                for reading in item["readings"]:
                    self.assertGreaterEqual(reading["t"], up["sent"], (name, reading))


class ConcurrentOperationTest(unittest.TestCase):
    """8. Every fault starts while all four robots are working (R8), S6 included."""

    def fault_starts(self, name):
        starts = [r["t"] for r in truth(name) if r["kind"] == "FAULT"]
        starts += [r["t"] for r in truth(name) if r["kind"] == "LINK" and not r["up"]]
        starts += [r["t"] for r in truth(name) if r["kind"] == "OCCLUSION" and r["hidden"]]
        return starts

    def test_all_four_robots_are_working_when_each_fault_starts(self):
        for name in ALL:
            starts = self.fault_starts(name)
            if name == "s1_normal":
                self.assertEqual([], starts)
                continue
            self.assertTrue(starts, name)
            end = result(name).end_tick / 10
            for robot in ("RT", "LG", "MF", "HT"):
                begin = min(e["t"] for e in of(name, "TASK", robot))
                idle = [e["t"] for e in of(name, "IDLE", robot)] or [end]
                for start in starts:
                    self.assertTrue(begin <= start < idle[0], (name, robot, start))


class RecoveryOutcomeTest(unittest.TestCase):
    """9. Each pair resumes from the confirmed point; nothing done is redone."""

    def step_commands(self, name, robot, task_run):
        return [(c["step"], c["skill"], c["attempt"], c["variant"]) for c in of(name, "CMD", robot, task_run=task_run)
                if c["purpose"] == "step"]

    def test_stacking_resumes_at_the_stack_step(self):
        self.assertEqual([(1, "pick", 1, None), (2, "transport", 1, None), (3, "stack", 1, None)],
                         self.step_commands("s4a_stack_done", "LG", "LG-3#1"))
        self.assertEqual([(1, "pick", 1, None), (2, "transport", 1, None), (3, "stack", 1, None),
                          (3, "stack", 2, "re_approach")], self.step_commands("s4b_stack_not_done", "LG", "LG-3#1"))

    def test_fastening_redoes_only_the_screw_that_is_under_torque(self):
        done = self.step_commands("s4c_fasten_done", "MF", "MF-2#1")
        not_done = self.step_commands("s4d_fasten_not_done", "MF", "MF-2#1")
        self.assertEqual([1, 2, 3, 4, 5, 6], [s for s, *_ in done])
        self.assertEqual([1, 2, 3, 4, 5, 5, 6], [s for s, *_ in not_done])
        self.assertEqual((5, "fasten.torque", 2, "reseat_bit"), not_done[5])
        [verdict] = [v for v in of("s4d_fasten_not_done", "VERDICT", "MF") if v.get("step") == 5 and v["attempt"] == 1]
        torque = [c for c in verdict["evidence"] if c["check"].startswith("torque_nm")][0]
        self.assertEqual(("FALSE", "MF.tool_controller"), (torque["result"], torque["readings"][0]["sensor"]))

    def test_every_outage_scenario_still_finishes_all_twelve_tasks(self):
        for name, _ in OUTAGES:
            self.assertEqual(12, sum(len(loop.done) for loop in result(name).orchestrator.loops.values()), name)
            self.assertEqual([], result(name).orchestrator.tickets, name)


class FaultsStayHiddenTest(unittest.TestCase):
    """The orchestrator's log never names a scenario or a fault, in every scenario."""

    FORBIDDEN_KEYS = {"fault", "faults", "nth", "robot_reason", "apply", "set", "seed", "effect", "trigger",
                      "occlude", "occlusion", "link_cut", "after_s", "down_s", "until", "subjects", "hidden"}

    def test_no_scenario_name_fault_id_or_fault_field_in_any_event_log(self):
        plan = [(e["robot"], e["tasks"]) for e in of("s1_normal", "PLAN")]
        for name in ALL:
            text = "\n".join(event_lines(name))
            self.assertNotIn(name, text)
            for fault in truth(name)[0]["faults"]:
                self.assertNotIn(fault["fault"], text)
            for event in events(name):
                self.assertFalse(self.FORBIDDEN_KEYS & set(event), (name, event["kind"]))
            self.assertEqual(plan, [(e["robot"], e["tasks"]) for e in of(name, "PLAN")], name)

    def test_an_outage_scenario_is_reproducible(self):
        from tests.scenario_runs import SCENARIOS, _TMP
        from fleet.run import run

        again = run(SCENARIOS / "s4b_stack_not_done.toml", f"{_TMP.name}/s4b_again")
        self.assertEqual(result("s4b_stack_not_done").hashes, again.hashes)


if __name__ == "__main__":
    unittest.main()
