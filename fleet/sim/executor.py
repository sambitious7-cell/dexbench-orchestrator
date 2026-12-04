"""The virtual executor: four robots, their cells' sensors, and the network.

Per tick (docs/architecture.md section 5), after the network delivers messages:
robots take commands, robots advance, robots send heartbeats, sensors observe.
Everything happens in robot-id order, then sensor-id order.

The executor writes truth.jsonl: the initial world, every command the robots
received, every change to the world, and the final world. The orchestrator never
reads it; the auditor (stage 6) does, after the run.
"""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any

from fleet.catalog import Catalog
from fleet.jsonlog import JsonlLog
from fleet.protocol import Command, JournalQuery, Message, OperatorRequest, seconds, ticks
from fleet.site import Site

from .faults import Fault, FaultPlan
from .network import Network
from .operator import DEFAULT_RESPOND_S, Operator, OperatorScript
from .robot import Active, Robot
from .sensors import Sensor
from .world import World


class SceneError(Exception):
    pass


def load_scene(path: Path | str, site: Site) -> dict[str, dict[str, dict[str, Any]]]:
    """Subjects and their initial fields, per robot cell."""
    path = Path(path)
    try:
        with path.open("rb") as handle:
            cells = tomllib.load(handle).get("cells", {})
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise SceneError(f"{path.name}: {exc}") from exc
    unknown = sorted(set(cells) - set(site.robots))
    if unknown:
        raise SceneError(f"{path.name}: cells {unknown} have no robot in site.toml")
    scene = {robot: {name: dict(fields) for name, fields in cells.get(robot, {}).items()} for robot in site.robots}
    for robot, subjects in scene.items():
        if robot in subjects:
            raise SceneError(f"{path.name}: subject {robot!r} has the same name as a robot")
        subjects[robot] = {"holding": None}  # every robot starts with an empty hand
    return scene


class Executor:
    def __init__(self, catalog: Catalog, site: Site, scene: dict[str, dict[str, dict[str, Any]]], seed: int,
                 truth: JsonlLog, faults: list[Fault] = (), operator: OperatorScript | None = None):
        self.site = site
        self.truth = truth
        self.world = World(scene)
        for fault in faults:
            unknown = sorted(subject for subject in fault.set if subject not in self.world.fields)
            if fault.occlude is not None:
                cell = set(self.world.subjects_in(fault.robot))
                unknown += sorted(subject for subject in fault.occlude.subjects if subject not in cell)
            if unknown:
                raise SceneError(f"fault {fault.id}: refers to subject(s) not in {fault.robot}'s cell: {unknown}")
        self.plan = FaultPlan(list(faults))
        self.robots = {robot: Robot(robot, catalog, self.world, truth, self.plan, self._command_started)
                       for robot in sorted(site.robots)}
        self.sensors = sorted(
            (Sensor(robot, catalog.sensors[kind], seed) for robot, entry in site.robots.items() for kind in entry.sensors),
            key=lambda sensor: sensor.id,
        )
        self.network = Network(sorted(site.robots), site.latency_ticks, truth)
        self.network.on_command_sent = self._command_sent
        self.occlusions: list[tuple[int, str, Fault]] = []  # (start tick, robot, fault); started once start <= tick
        self._started: set[str] = set()  # fault ids whose occlusion has begun
        script = operator or OperatorScript(ticks(DEFAULT_RESPOND_S), ())
        self.operator = Operator(script, catalog, self.world, self.robots, truth, self._clear_cell)
        truth.write({"t": 0.0, "kind": "INIT", "seed": seed, "faults": [f.summary() for f in faults],
                     "world": self.world.snapshot()})

    def step(self, tick: int, inbox: list[Message]) -> None:
        out: list[Message] = []
        for message in inbox:
            if isinstance(message, Command):
                self.robots[message.robot].receive(tick, message, out)
            elif isinstance(message, JournalQuery):
                self.robots[message.robot].report(tick, message, out)
            elif isinstance(message, OperatorRequest):
                self.operator.receive(tick, message, out)
        for robot in self.robots.values():
            robot.advance(tick, out)
        self.operator.advance(tick, out)
        if tick % self.site.heartbeat_ticks == 0:
            for robot in self.robots.values():
                robot.heartbeat(tick, out)
        for message in out:
            self.network.send_up(tick, message)
        for start, robot, fault in self.occlusions:
            if start <= tick and fault.id not in self._started:
                self._started.add(fault.id)
                self.truth.write({"t": seconds(tick), "robot": robot, "kind": "OCCLUSION", "fault": fault.id,
                                  "hidden": True, "subjects": list(fault.occlude.subjects), "sensors": list(fault.occlude.sensors)})
        for sensor in self.sensors:
            observation = sensor.observe(tick, self.world, self._hidden(sensor, tick))
            if observation is not None:
                self.network.send_up(tick, observation, sensor.path)

    # --- fault hooks ------------------------------------------------------------

    def _command_sent(self, tick: int, cmd: Command) -> None:
        for fault in self.plan.on_sent(cmd):
            if fault.link is not None:
                self.network.schedule_cut(tick + fault.link.after, fault.link.down, fault.link.path, fault.robot, fault.id)

    def _end_occlusions(self, tick: int, robot: str, why: str, everything: bool) -> None:
        for start, owner, fault in list(self.occlusions):
            if owner == robot and fault.id in self._started and (everything or fault.occlude.until == "next_command"):
                self.occlusions.remove((start, owner, fault))
                self.truth.write({"t": seconds(tick), "robot": owner, "kind": "OCCLUSION", "fault": fault.id,
                                  "hidden": False, "subjects": list(fault.occlude.subjects), "why": why})

    def _clear_cell(self, tick: int, robot: str, why: str) -> None:
        """The operator removes whatever blocks the cameras in this robot's cell."""
        self._end_occlusions(tick, robot, why, everything=True)

    def _command_started(self, tick: int, robot: Robot, active: Active) -> None:
        """A robot starts a new command: its arm moves, so occlusions it caused before end."""
        self._end_occlusions(tick, robot.id, f"{active.cmd.cmd_id} started", everything=False)
        fault = active.fault
        if fault is None:
            return
        if fault.link is not None and fault.trigger == "received":
            self.network.schedule_cut(tick + fault.link.after, fault.link.down, fault.link.path, robot.id, fault.id)
        if fault.occlude is not None:
            self.occlusions.append((active.work_at, robot.id, fault))

    def _hidden(self, sensor: Sensor, tick: int) -> set[str]:
        hidden: set[str] = set()
        for start, robot, fault in self.occlusions:
            if robot == sensor.robot and start <= tick and sensor.spec.name in fault.occlude.sensors:
                hidden.update(fault.occlude.subjects)
        return hidden

    def finish(self, tick: int) -> None:
        self.truth.write({"t": seconds(tick), "kind": "FINAL", "world": self.world.snapshot()})
