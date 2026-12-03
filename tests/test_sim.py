"""The virtual executor: skill effects, pre-condition checks, the command journal,
sensor noise, and message delivery."""

import dataclasses
import unittest
from pathlib import Path

from fleet.catalog import load_catalog
from fleet.jsonlog import JsonlLog
from fleet.protocol import (ACCEPTED, FAILED, NOT_RECEIVED, RUNNING, SUCCEEDED, Command, Heartbeat, JournalEntry,
                            JournalQuery, Observation, Response)
from fleet.sim import effects
from fleet.sim.executor import Executor, load_scene
from fleet.sim.faults import FaultError, FaultPlan, load_faults
from fleet.sim.robot import phase_ticks
from fleet.sim.sensors import Sensor
from fleet.site import load_site

SCENARIOS = Path(__file__).resolve().parents[1] / "scenarios"


class ExecutorHarness:
    """An executor driven directly, without the orchestrator."""

    def __init__(self):
        self.catalog = load_catalog()
        self.site = load_site(SCENARIOS / "site.toml", self.catalog)
        self.truth = JsonlLog()
        self.executor = Executor(self.catalog, self.site, load_scene(SCENARIOS / "scene.toml", self.site), 1, self.truth)
        self.tick = 0
        self.received = []

    def command(self, cmd_id, robot, skill, **args):
        return Command(cmd_id, robot, "test#1", 1, skill, args, self.tick)

    def run(self, ticks, commands=()):
        """Sends the commands now, then advances `ticks` ticks, collecting what reaches the orchestrator."""
        for cmd in commands:
            self.executor.network.send_down(self.tick, cmd)
        for _ in range(ticks):
            self.tick += 1
            to_robots, to_orchestrator = self.executor.network.deliver(self.tick)
            self.received += to_orchestrator
            self.executor.step(self.tick, to_robots)
        return self

    def responses(self, cmd_id):
        return [m for m in self.received if isinstance(m, Response) and m.cmd_id == cmd_id]


class EffectsTest(unittest.TestCase):
    def setUp(self):
        self.h = ExecutorHarness()
        self.world = self.h.executor.world

    def test_pick_puts_the_object_in_hand_and_off_its_source(self):
        post = effects.bind(self.h.catalog.skills["pick.constrained"].post, {"object": "drink_1", "source": "fridge_1.shelf_2"})
        effects.apply(post, "RT", self.world)
        self.assertEqual("drink_1", self.world.get("RT", "holding"))
        self.assertEqual("RT.hand", self.world.get("drink_1", "place"))

    def test_in_spec_values(self):
        self.assertEqual(1.2, effects.in_spec_value(1.08, 1.32))
        self.assertEqual(6, effects.in_spec_value(6, 6))
        self.assertEqual(303.0, effects.in_spec_value(300, None))
        self.assertEqual(96.0, effects.in_spec_value(95, None))
        self.assertEqual(2.5, effects.in_spec_value(None, 5))
        self.assertEqual(0, effects.in_spec_value(None, 0))

    def test_an_object_cannot_leave_its_place_unless_the_robot_holds_it(self):
        with self.assertRaises(effects.EffectError):
            effects.apply([{"pred": "at", "object": "box_33", "place": "infeed_1", "negate": True}], "LG", self.world)

    def test_a_robot_cannot_hold_two_objects(self):
        effects.apply([{"pred": "in_hand", "object": "drink_1"}], "RT", self.world)
        with self.assertRaises(effects.EffectError):
            effects.apply([{"pred": "in_hand", "object": "label_17"}], "RT", self.world)


class RobotTest(unittest.TestCase):
    def setUp(self):
        self.h = ExecutorHarness()

    def test_a_skill_runs_through_its_phases_then_reports(self):
        cmd = self.h.command("LG-0001", "LG", "pick.constrained", object="box_31", source="cage_1.slot_3")
        total = sum(phase_ticks(self.h.catalog.skills["pick.constrained"]))
        self.h.run(total + 2, [cmd])
        statuses = [r.status for r in self.h.responses("LG-0001")]
        self.assertEqual([ACCEPTED, SUCCEEDED], statuses)
        self.assertEqual("box_31", self.h.executor.world.get("LG", "holding"))
        kinds = [r["kind"] for r in self.h.truth.records if r.get("cmd_id") == "LG-0001"]
        self.assertEqual(["CMD_RECEIVED", "PHASE", "EFFECT", "PHASE", "CMD_DONE"], kinds)

    def test_a_false_precondition_fails_without_touching_the_world(self):
        before = self.h.executor.world.snapshot()
        cmd = self.h.command("LG-0001", "LG", "stack", object="box_33", target="pallet_1.L1.S2", tol_mm=10, tol_deg=3, settle_s=2)
        self.h.run(3, [cmd])
        [response] = self.h.responses("LG-0001")
        self.assertEqual(FAILED, response.status)
        self.assertIn("in_hand", response.reason)
        self.assertEqual(before, self.h.executor.world.snapshot())

    def test_a_repeated_cmd_id_is_not_run_again(self):
        cmd = self.h.command("HT-0001", "HT", "pick", object="cloth_1", source="cleaning_caddy_1")
        total = sum(phase_ticks(self.h.catalog.skills["pick"]))
        self.h.run(total + 2, [cmd])
        self.h.run(3, [cmd])  # the same command again, after it finished
        statuses = [(r.status, r.signals.get("replayed", False)) for r in self.h.responses("HT-0001")]
        self.assertEqual([(ACCEPTED, False), (SUCCEEDED, False), (SUCCEEDED, True)], statuses)
        received = [r for r in self.h.truth.records if r["kind"] == "CMD_RECEIVED" and r["cmd_id"] == "HT-0001"]
        self.assertEqual(1, len(received))
        effects_applied = [r for r in self.h.truth.records if r["kind"] == "EFFECT" and r["cmd_id"] == "HT-0001"]
        self.assertEqual(1, len(effects_applied))


class SensorTest(unittest.TestCase):
    def setUp(self):
        self.h = ExecutorHarness()

    def test_noise_is_bounded_deterministic_and_independent_of_other_subjects(self):
        spec = self.h.catalog.sensors["tool_controller"]
        world = self.h.executor.world
        world.set("bracket_1.S4", "torque_nm", 1.2)
        first = Sensor("MF", spec, seed=7).observe(10, world)
        again = Sensor("MF", spec, seed=7).observe(10, world)
        self.assertEqual(first, again)
        torque = {v.subject: v.fields["torque_nm"] for v in first.views}
        self.assertLessEqual(abs(torque["bracket_1.S4"] - 1.2), spec.noise["torque_nm"] + 1e-9)
        world.set("bracket_1.S1", "torque_nm", 0.9)  # another subject changes
        changed = Sensor("MF", spec, seed=7).observe(10, world)
        self.assertEqual(torque["bracket_1.S4"], {v.subject: v.fields["torque_nm"] for v in changed.views}["bracket_1.S4"])

    def test_measuring_the_same_value_again_gives_the_same_reading(self):
        spec = self.h.catalog.sensors["tool_controller"]
        world = self.h.executor.world
        world.set("bracket_1.S4", "torque_nm", 1.081)
        sensor = Sensor("MF", spec, seed=1)
        readings = {
            {v.subject: v for v in sensor.observe(tick, world).views}["bracket_1.S4"].fields["torque_nm"]
            for tick in (5, 10, 15, 20, 25)
        }
        self.assertEqual(1, len(readings))  # waiting does not change a reading of an unchanged value

    def test_hidden_subjects_are_reported_without_fields(self):
        spec = self.h.catalog.sensors["cam_fixed"]
        observation = Sensor("MF", spec, seed=1).observe(0, self.h.executor.world, hidden={"bracket_1.S4"})
        view = {v.subject: v for v in observation.views}["bracket_1.S4"]
        self.assertFalse(view.visible)
        self.assertEqual({}, view.fields)

    def test_sensors_report_on_their_period_after_one_tick_of_latency(self):
        self.h.run(10)  # ticks 1..10: samples at 5 and 10; the one from tick 10 arrives at 11
        observations = [m for m in self.h.received if isinstance(m, Observation)]
        self.assertEqual({5}, {m.tick for m in observations})
        self.assertEqual(sorted(s.id for s in self.h.executor.sensors), sorted(m.sensor for m in observations))


class FaultTest(unittest.TestCase):
    def setUp(self):
        self.catalog = load_catalog()
        self.site = load_site(SCENARIOS / "site.toml", self.catalog)

    def fault(self, **changes):
        entry = {"id": "f1", "robot": "RT", "skill": "pick.constrained", "args": {"object": "drink_1"}, "nth": 2,
                 "report": "FAILED", "effect": "none"}
        entry.update(changes)
        return load_faults([entry], self.catalog, self.site)

    def test_a_fault_fires_on_the_nth_matching_execution_only(self):
        plan = FaultPlan(self.fault())

        def start(cmd_id, **args):
            return plan.on_start("RT", Command(cmd_id, "RT", "t#1", 1, "pick.constrained", args, 0))

        self.assertIsNone(start("RT-0001", object="drink_1", source="s"))
        self.assertIsNone(start("RT-0002", object="other", source="s"))  # does not match, not counted
        self.assertEqual("f1", start("RT-0003", object="drink_1", source="s").id)
        self.assertIsNone(start("RT-0004", object="drink_1", source="s"))

    def test_invalid_faults_are_rejected(self):
        for changes in ({"robot": "XX"}, {"skill": "retract_to_view"}, {"nth": 0}, {"report": "MAYBE"},
                        {"effect": "half"}, {"args": {"colour": "red"}}, {"apply": [{"pred": "teleported"}]}):
            with self.assertRaises(FaultError, msg=changes):
                self.fault(**changes)

    def test_a_failed_grasp_changes_nothing_and_reports_failed(self):
        h = ExecutorHarness()
        faults = load_faults([{"id": "f1", "robot": "RT", "skill": "pick.constrained", "report": "FAILED",
                               "robot_reason": "grasp not detected", "effect": "none"}], h.catalog, h.site)
        h.executor = Executor(h.catalog, h.site, load_scene(SCENARIOS / "scene.toml", h.site), 1, h.truth, faults)
        before = h.executor.world.snapshot()
        cmd = h.command("RT-0001", "RT", "pick.constrained", object="drink_1", source="fridge_1.shelf_2")
        h.run(sum(phase_ticks(h.catalog.skills["pick.constrained"])) + 2, [cmd])
        final = h.responses("RT-0001")[-1]
        self.assertEqual((FAILED, "grasp not detected"), (final.status, final.reason))
        self.assertEqual(before, h.executor.world.snapshot())
        self.assertEqual(["f1"], [r["fault"] for r in h.truth.records if r["kind"] == "FAULT"])


if __name__ == "__main__":
    unittest.main()


class JournalTest(unittest.TestCase):
    """The robot answers JournalQuery from its own record (docs/stage-4.md, 확정 2·3)."""

    def setUp(self):
        self.h = ExecutorHarness()
        self.total = sum(phase_ticks(self.h.catalog.skills["pick"]))

    def entries(self, cmd_id):
        return [m for m in self.h.received if isinstance(m, JournalEntry) and m.cmd_id == cmd_id]

    def query(self, cmd_id, robot="HT"):
        self.h.run(3, [JournalQuery(cmd_id, robot, self.h.tick)])
        return self.entries(cmd_id)[-1]

    def test_states_through_a_command_life(self):
        self.assertEqual((NOT_RECEIVED, None), (self.query("HT-0001").status, self.query("HT-0001").response))
        cmd = self.h.command("HT-0001", "HT", "pick", object="cloth_1", source="cleaning_caddy_1")
        self.h.run(5, [cmd])
        self.assertEqual(RUNNING, self.query("HT-0001").status)
        self.h.run(self.total)
        done = self.query("HT-0001")
        self.assertEqual((SUCCEEDED, SUCCEEDED), (done.status, done.response.status))
        final = [r for r in self.h.responses("HT-0001") if r.status == SUCCEEDED][0]
        self.assertEqual(final, done.response)  # the stored final response, with its original tick

    def test_the_entry_carries_no_world_changes_or_measurements(self):
        self.assertEqual({"cmd_id", "robot", "status", "tick", "response"},
                         {f.name for f in dataclasses.fields(JournalEntry)})
        cmd = self.h.command("MF-0001", "MF", "pick", object="driver_1", source="tool_stand_1")
        self.h.run(self.total + 2, [cmd])
        entry = self.query("MF-0001", "MF")
        self.assertEqual({"gripper"}, set(entry.response.signals))  # the robot's own signal only

    def test_a_duplicate_while_running_or_after_is_not_executed_again(self):
        cmd = self.h.command("HT-0001", "HT", "pick", object="cloth_1", source="cleaning_caddy_1")
        self.h.run(5, [cmd])
        self.h.run(self.total, [cmd])  # again while running, then wait past the end
        self.h.run(3, [cmd])  # and again after it finished
        statuses = [(r.status, r.signals.get("replayed", False)) for r in self.h.responses("HT-0001")]
        self.assertEqual([(ACCEPTED, False), (ACCEPTED, True), (SUCCEEDED, False), (SUCCEEDED, True)], statuses)
        kinds = [r["kind"] for r in self.h.truth.records if r.get("cmd_id") == "HT-0001"]
        self.assertEqual(1, kinds.count("CMD_RECEIVED"))
        self.assertEqual(1, kinds.count("EFFECT"))
        self.assertEqual(2, kinds.count("DUPLICATE"))


class LinkAndOcclusionTest(unittest.TestCase):
    """Link cuts and occlusions injected by faults (docs/stage-4.md)."""

    def harness(self, **fault):
        h = ExecutorHarness()
        entry = {"id": "f1", "robot": "MF", "skill": "fasten.torque", "args": {"screw": "bracket_1.S1"}, **fault}
        faults = load_faults([entry], h.catalog, h.site)
        h.executor = Executor(h.catalog, h.site, load_scene(SCENARIOS / "scene.toml", h.site), 1, h.truth, faults)
        h.executor.world.set("MF", "holding", "driver_1")
        h.executor.world.set("driver_1", "place", "MF.hand")
        return h

    def fasten(self, h, cmd_id="MF-0001"):
        return h.command(cmd_id, "MF", "fasten.torque", tool="driver_1", screw="bracket_1.S1",
                         torque_nm=1.2, torque_min=1.08, torque_max=1.32)

    def test_during_a_cut_the_robot_finishes_the_skill_but_its_messages_are_lost(self):
        h = self.harness(link={"after_s": 0.3, "down_s": 6.0})
        h.run(70, [self.fasten(h)])
        self.assertEqual([ACCEPTED], [r.status for r in h.responses("MF-0001")])  # SUCCEEDED was lost
        record = h.executor.robots["MF"].journal["MF-0001"]
        self.assertEqual(SUCCEEDED, record.status)  # but the robot finished and kept the result
        links = [(r["t"], r["up"]) for r in h.truth.records if r["kind"] == "LINK"]
        self.assertEqual([(0.4, False), (6.4, True)], links)
        beats = sorted(m.tick for m in h.received if isinstance(m, Heartbeat) and m.robot == "MF")
        self.assertFalse([t for t in beats if 4 <= t < 64])  # heartbeats sent while down never arrive
        tool = [m for m in h.received if isinstance(m, Observation) and m.sensor == "MF.tool_controller"]
        self.assertFalse([m for m in tool if 4 <= m.tick < 64])  # nor robot-mounted sensor data

    def test_a_cut_triggered_when_the_command_is_sent_loses_it_in_transit(self):
        h = self.harness(trigger="sent", link={"after_s": 0.1, "down_s": 2.0})
        h.run(30, [self.fasten(h)])
        self.assertNotIn("MF-0001", h.executor.robots["MF"].journal)
        drops = [r for r in h.truth.records if r["kind"] == "DROP"]
        self.assertEqual([("Command", "MF-0001", "link down on arrival")], [(d["message"], d["cmd_id"], d["why"]) for d in drops])

    def test_an_occlusion_lasts_from_the_work_phase_until_the_next_command(self):
        h = self.harness(occlude={"subjects": ["bracket_1.S1"], "sensors": ["cam_fixed"]})
        h.run(60, [self.fasten(h)])
        h.run(30, [h.command("MF-0002", "MF", "retract_to_view")])
        views = [(m.tick, {v.subject: v.visible for v in m.views}["bracket_1.S1"])
                 for m in h.received if isinstance(m, Observation) and m.sensor == "MF.cam_fixed"]
        hidden = [t for t, visible in views if not visible]
        self.assertEqual((15, 60), (min(hidden), max(hidden)))  # work phase starts at 1.3 s; next command at 6.1 s
        self.assertTrue(all(visible for t, visible in views if t > 61))
