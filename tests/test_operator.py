"""The operator desk's rules, the check after the operator, and the scripted operator (docs/stage-5.md)."""

import unittest

from fleet.catalog import load_catalog
from fleet.orchestrator.belief import Belief
from fleet.orchestrator.evaluate import Truth
from fleet.orchestrator.log import EventLog
from fleet.orchestrator.operator_desk import OperatorDesk
from fleet.orchestrator.planner import plan_task
from fleet.orchestrator.recovery import operator_resume
from fleet.orchestrator.robot_loop import STEP_POST, Context, RobotLoop
from fleet.orchestrator.verifier import Act, Outcome, decide, verdict_for
from fleet.protocol import DONE, FAILED, STARTED, UNABLE, OperatorReport, OperatorRequest, Response, ticks
from fleet.sim import effects
from fleet.sim.operator import OperatorAction, OperatorScript, OperatorScriptError, load_operator
from fleet.site import load_site

from tests.test_sim import SCENARIOS, ExecutorHarness


class FakeLoop:
    def __init__(self, waiting=None):
        self.waiting = waiting
        self.assigned = []
        self.reports = []

    def waiting_for(self, ticket_id):
        return ticket_id == self.waiting

    def on_operator_assigned(self, tick, ticket_id):
        self.assigned.append(ticket_id)

    def on_operator_report(self, tick, report):
        self.reports.append(report.status)


class FakeLink:
    def __init__(self, up=True):
        self.up = up


def ticket(ticket_id, robot, priority, opened):
    return {"ticket": ticket_id, "robot": robot, "priority": priority, "opened": opened, "task_run": f"{robot}-1#1",
            "goal_kind": "step_post", "skill": "pick", "args": {}, "goal": [], "request": "r", "must_not": []}


class OperatorDeskTest(unittest.TestCase):
    def setUp(self):
        self.desk = OperatorDesk(EventLog())
        self.out = []

    def assign(self, loops, links=None):
        links = links or {robot: FakeLink() for robot in loops}
        return self.desk.assign(10, loops, links, self.out)

    def test_p1_goes_before_a_p2_that_was_opened_earlier_and_ties_go_by_opening_time(self):
        for t in (ticket("TK-001", "HT", "P2", 30.0), ticket("TK-002", "MF", "P1", 40.0), ticket("TK-003", "RT", "P1", 35.0)):
            self.desk.open(t)
        self.assertEqual(["TK-003", "TK-002", "TK-001"], [t["ticket"] for t in self.desk.ordered()])
        self.assertEqual((3, 3), self.desk.position("TK-001"))
        loops = {"HT": FakeLoop("TK-001"), "MF": FakeLoop("TK-002"), "RT": FakeLoop("TK-003")}
        self.assertEqual("TK-003", self.assign(loops)["ticket"])
        self.assertEqual(["TK-003"], loops["RT"].assigned)
        [request] = self.out
        self.assertIsInstance(request, OperatorRequest)
        self.assertEqual(("TK-003", "RT", "step_post", 10), (request.ticket, request.robot, request.kind, request.tick))

    def test_one_ticket_at_a_time_and_started_does_not_free_the_operator(self):
        self.desk.open(ticket("TK-001", "HT", "P1", 1.0))
        self.desk.open(ticket("TK-002", "MF", "P1", 2.0))
        loops = {"HT": FakeLoop("TK-001"), "MF": FakeLoop("TK-002")}
        self.assign(loops)
        self.assertIsNone(self.assign(loops))
        self.desk.on_report(12, OperatorReport("TK-001", "HT", STARTED, 12), loops)
        self.assertIsNone(self.assign(loops))
        self.desk.on_report(20, OperatorReport("TK-001", "HT", DONE, 20), loops)
        self.assertEqual([STARTED, DONE], loops["HT"].reports)
        self.assertEqual("TK-002", self.assign(loops)["ticket"])
        self.assertFalse(self.desk.idle)
        self.desk.on_report(30, OperatorReport("TK-002", "MF", UNABLE, 30, "no access"), loops)
        self.assertTrue(self.desk.idle)

    def test_a_ticket_waits_while_its_robot_link_is_down_or_the_robot_is_not_waiting(self):
        self.desk.open(ticket("TK-001", "HT", "P1", 1.0))
        self.desk.open(ticket("TK-002", "MF", "P2", 2.0))
        loops = {"HT": FakeLoop("TK-001"), "MF": FakeLoop(None)}
        links = {"HT": FakeLink(up=False), "MF": FakeLink()}
        self.assertIsNone(self.assign(loops, links))  # HT: no link; MF: not waiting for its ticket yet
        loops["MF"].waiting = "TK-002"
        self.assertEqual("TK-002", self.assign(loops, links)["ticket"])  # the P2 goes first: the P1 cannot
        self.assertEqual([], loops["HT"].assigned)


class OperatorResumeTest(unittest.TestCase):
    def test_the_goal_must_be_observed_true_before_resuming(self):
        self.assertEqual(("O2", Act.PROCEED), (operator_resume(Truth.TRUE, False).rule, operator_resume(Truth.TRUE, False).act))
        for goal, timed_out in ((Truth.FALSE, False), (Truth.UNKNOWN, True), (Truth.WAITING, True)):
            decision = operator_resume(goal, timed_out)
            self.assertEqual(("O3", Act.ESCALATE, "P1"), (decision.rule, decision.act, decision.priority), goal)
        self.assertIsNone(operator_resume(Truth.WAITING, False))
        self.assertIsNone(operator_resume(Truth.UNKNOWN, False))


def request(ticket_id, robot, skill, goal, tick=0):
    return OperatorRequest(ticket_id, robot, "test#1", "step_post", skill, {}, tuple(goal), "do it", (), tick)


class ScriptedOperatorTest(unittest.TestCase):
    def setUp(self):
        self.h = ExecutorHarness()
        args = {"object": "plate_stack_1", "source": "dish_shelf_A"}
        self.goal = effects.bind(self.h.catalog.skills["pick.bimanual"].post, args)

    def reports(self):
        return [(m.ticket, m.status) for m in self.h.received if isinstance(m, OperatorReport)]

    def test_the_operator_takes_control_reaches_the_goal_and_hands_the_robot_back(self):
        # sent at tick 0, received at 1, control taken 2 s later at 21, STARTED arrives at 22
        self.h.run(22, [request("TK-9", "HT", "pick.bimanual", self.goal)])
        self.assertEqual([("TK-9", STARTED)], self.reports())
        self.assertEqual("TK-9", self.h.executor.robots["HT"].teleop)
        self.h.run(3, [self.h.command("HT-0099", "HT", "pick", object="cloth_1", source="cleaning_caddy_1")])
        [response] = self.h.responses("HT-0099")
        self.assertIsInstance(response, Response)
        self.assertEqual(("FAILED", "under teleoperation (TK-9)"), (response.status, response.reason))
        self.h.run(140)  # max(8 s, 2 × 7 s nominal) = 14 s under teleoperation
        self.assertEqual([("TK-9", STARTED), ("TK-9", DONE)], self.reports())
        self.assertIsNone(self.h.executor.robots["HT"].teleop)
        self.assertEqual(("plate_stack_1", "HT.hand"),
                         (self.h.executor.world.get("HT", "holding"), self.h.executor.world.get("plate_stack_1", "place")))

    def test_a_scripted_unable_leaves_the_world_as_it_was(self):
        action = OperatorAction("HT", "pick.bimanual", 3.0, UNABLE, "cart blocked")
        self.h.executor.operator.script = OperatorScript(ticks(1.0), (action,))
        before = self.h.executor.world.snapshot()
        self.h.run(42, [request("TK-9", "HT", "pick.bimanual", self.goal)])
        self.assertEqual([("TK-9", STARTED), ("TK-9", UNABLE)], self.reports())
        self.assertEqual(before, self.h.executor.world.snapshot())

    def test_a_second_ticket_while_busy_is_refused(self):
        self.h.run(5, [request("TK-1", "HT", "pick.bimanual", self.goal)])
        self.h.run(3, [request("TK-2", "RT", None, [])])
        self.assertEqual([("TK-2", UNABLE)], self.reports())


class LoopWithOperatorTest(unittest.TestCase):
    """The robot loop's side: R1 for an untouched P2 task, H2 for P1, UNABLE (O4), and O3."""

    def setUp(self):
        catalog = load_catalog()
        site = load_site(SCENARIOS / "site.toml", catalog)
        self.log = EventLog()
        self.desk = OperatorDesk(self.log)
        ctx = Context(catalog, Belief(), self.log, desk=self.desk)
        queue = [plan_task(catalog, "HT-1", "HT"), plan_task(catalog, "HT-3", "HT")]
        self.loop = RobotLoop(site.robots["HT"], queue, ctx)
        self.loop._start_next(0)

    def escalate(self, outcome):
        task = self.loop.task
        step = task.current_step()
        decision = decide(outcome, step.skill.rerun, 0)
        self.loop._escalate(10, task, step, STEP_POST, verdict_for(FAILED, outcome), outcome, decision, [])
        return decision

    def actions(self):
        return [(e["action"], e["rule"]) for e in self.log.records if e["kind"] == "ACTION"]

    def test_an_untouched_p2_task_is_put_off_for_an_independent_next_task(self):
        self.assertEqual("P2", self.escalate(Outcome.RETRYABLE).priority)
        self.assertEqual(("AUTO", "HT-3#1", ["HT-1#1"]),
                         (self.loop.mode.value, self.loop.task.run_id, [t.run_id for t, _ in self.loop.deferred]))
        self.assertIsNotNone(self.loop.gate_since)  # HT-3's first command passes the resume check (A8)
        self.assertTrue(self.desk.idle)  # not at the desk until the next task boundary
        self.assertIn(("DEFER", "R1"), self.actions())

    def test_p1_waits_in_place_and_unable_stops_the_robot(self):
        self.assertEqual("P1", self.escalate(Outcome.CHANGED).priority)
        self.assertEqual(("HOLD", "HT-1#1"), (self.loop.mode.value, self.loop.task.run_id))
        [ticket] = self.desk.queue
        self.assertTrue(self.loop.waiting_for(ticket["ticket"]))
        self.desk.assign(11, {"HT": self.loop}, {"HT": FakeLink()}, [])
        self.assertEqual("TELEOP", self.loop.mode.value)
        self.loop.on_operator_report(30, OperatorReport(ticket["ticket"], "HT", UNABLE, 29, "no access"))
        self.assertEqual(("HOLD", None), (self.loop.mode.value, self.loop.ticket))
        self.assertTrue(self.loop.finished)
        self.assertEqual(("STOP", "O4"), self.actions()[-1])

    def test_a_done_that_is_not_observed_reopens_the_ticket_as_p1(self):
        self.escalate(Outcome.CHANGED)
        [ticket] = self.desk.queue
        self.desk.assign(11, {"HT": self.loop}, {"HT": FakeLink()}, [])
        self.loop.on_operator_report(30, OperatorReport(ticket["ticket"], "HT", DONE, 29))
        self.loop.advance(31, [])  # no observations after the report yet: keep waiting
        self.assertEqual("AUTO", self.loop.mode.value)
        self.loop.advance(30 + 15, [])  # deadline: still nothing observed
        self.assertEqual(("ESCALATE", "O3"), [a for a in self.actions() if a[0] == "ESCALATE"][-1])
        [reopened] = self.desk.queue
        self.assertEqual(("TK-002", "P1", "O3 OPERATOR_NOT_CONFIRMED"),
                         (reopened["ticket"], reopened["priority"], reopened["verdict"]))
        self.assertEqual("HOLD", self.loop.mode.value)


class OperatorScriptTest(unittest.TestCase):
    def setUp(self):
        h = ExecutorHarness()
        self.catalog, self.site = h.catalog, h.site

    def test_defaults_matching_and_errors(self):
        script = load_operator(None, self.catalog, self.site)
        self.assertEqual((20, ()), (script.respond_ticks, script.actions))
        script = load_operator({"actions": [{"robot": "HT", "skill": "pick.bimanual", "duration_s": 15},
                                            {"robot": "HT", "note": "any other"}]}, self.catalog, self.site)
        self.assertEqual(15, script.action_for(request("T", "HT", "pick.bimanual", [])).duration_s)
        self.assertEqual("any other", script.action_for(request("T", "HT", None, [])).note)
        self.assertIsNone(script.action_for(request("T", "RT", "pick", [])))
        for body in ({"respond_s": 0}, {"actions": [{"robot": "XX"}]}, {"actions": [{"robot": "HT", "skill": "fly"}]},
                     {"actions": [{"robot": "HT", "report": "MAYBE"}]}, {"actions": [{"robot": "HT", "duration_s": 0}]}):
            with self.assertRaises(OperatorScriptError, msg=body):
                load_operator(body, self.catalog, self.site)


if __name__ == "__main__":
    unittest.main()
