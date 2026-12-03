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
from fleet.protocol import Command, Message, seconds
from fleet.site import Site

from .faults import Fault, FaultPlan
from .network import Network
from .robot import Robot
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
                 truth: JsonlLog, faults: list[Fault] = ()):
        self.site = site
        self.truth = truth
        self.world = World(scene)
        for fault in faults:
            unknown = sorted(subject for subject in fault.set if subject not in self.world.fields)
            if unknown:
                raise SceneError(f"fault {fault.id}: set refers to unknown subject(s) {unknown}")
        plan = FaultPlan(list(faults))
        self.robots = {robot: Robot(robot, catalog, self.world, truth, plan) for robot in sorted(site.robots)}
        self.sensors = sorted(
            (Sensor(robot, catalog.sensors[kind], seed) for robot, entry in site.robots.items() for kind in entry.sensors),
            key=lambda sensor: sensor.id,
        )
        self.network = Network(sorted(site.robots), site.latency_ticks, truth)
        truth.write({"t": 0.0, "kind": "INIT", "seed": seed, "faults": [f.summary() for f in faults],
                     "world": self.world.snapshot()})

    def step(self, tick: int, inbox: list[Message]) -> None:
        out: list[Message] = []
        for message in inbox:
            if isinstance(message, Command):
                self.robots[message.robot].receive(tick, message, out)
        for robot in self.robots.values():
            robot.advance(tick, out)
        if tick % self.site.heartbeat_ticks == 0:
            for robot in self.robots.values():
                robot.heartbeat(tick, out)
        for message in out:
            self.network.send_up(tick, message)
        for sensor in self.sensors:
            observation = sensor.observe(tick, self.world)
            if observation is not None:
                self.network.send_up(tick, observation, sensor.path)

    def finish(self, tick: int) -> None:
        self.truth.write({"t": seconds(tick), "kind": "FINAL", "world": self.world.snapshot()})
