"""The upper system: one belief, one loop per robot, one event log.

Inputs are the catalog, the site and the work order, nothing else. Each tick it
takes the messages that arrived, updates the belief from observations, hands
responses to their robot's loop, and lets every loop advance in robot-id order.
"""

from __future__ import annotations

from fleet.catalog import Catalog
from fleet.protocol import Heartbeat, Message, Observation, Response
from fleet.site import Site

from .belief import Belief
from .log import EventLog
from .planner import plan_queues
from .robot_loop import Context, RobotLoop


class Orchestrator:
    def __init__(self, catalog: Catalog, site: Site, work_order: dict[str, list[str]], log: EventLog):
        self.log = log
        self.belief = Belief()
        self.last_heartbeat: dict[str, int] = {}
        ctx = Context(catalog, self.belief, log)
        self.tickets = ctx.tickets  # operator tickets, in the order they were opened
        queues = plan_queues(catalog, work_order)
        self.loops = {robot: RobotLoop(site.robots[robot], queues.get(robot, []), ctx) for robot in sorted(site.robots)}
        for robot in self.loops:
            log.event(0, robot, "PLAN", tasks=[run.run_id for run in queues.get(robot, [])])

    @property
    def finished(self) -> bool:
        return all(loop.finished for loop in self.loops.values())

    def step(self, tick: int, inbox: list[Message]) -> list[Message]:
        for message in inbox:
            if isinstance(message, Observation):
                self.belief.ingest(message)
        for message in inbox:
            if isinstance(message, Response):
                self.loops[message.robot].on_response(tick, message)
            elif isinstance(message, Heartbeat):
                self.last_heartbeat[message.robot] = message.tick  # link supervision comes in stage 4
        out: list[Message] = []
        for loop in self.loops.values():
            loop.advance(tick, out)
        return out
