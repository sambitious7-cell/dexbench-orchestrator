"""Stage 5 end to end: concurrent operation, the operator desk and resume after the operator
(docs/stage-5.md, 검증)."""

import unittest

from tests.scenario_runs import actions, of, result, truth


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
        self.assertEqual(12, sum(len(loop.done) for loop in result(self.NAME).orchestrator.loops.values()))


if __name__ == "__main__":
    unittest.main()
