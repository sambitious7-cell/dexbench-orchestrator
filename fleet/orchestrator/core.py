"""The upper system: one belief, one link monitor and one loop per robot, one event log.

Inputs are the catalog, the site and the work order, nothing else. Each tick it
takes the messages that arrived, updates the belief from observations, feeds
heartbeats to the link monitors (on its own clock), hands responses and journal
entries to their robot's loop, records heartbeat misses and link changes, and
lets every loop advance in robot-id order.
"""

from __future__ import annotations

from fleet.catalog import Catalog
from fleet.protocol import Heartbeat, JournalEntry, Message, Observation, Response, seconds
from fleet.site import Site

from .belief import Belief
from .link import LinkEvent, LinkMonitor
from .log import EventLog
from .planner import plan_queues
from .robot_loop import Context, RobotLoop


class Orchestrator:
    def __init__(self, catalog: Catalog, site: Site, work_order: dict[str, list[str]], log: EventLog):
        self.log = log
        self.belief = Belief()
        ctx = Context(catalog, self.belief, log)
        self.tickets = ctx.tickets  # operator tickets, in the order they were opened
        queues = plan_queues(catalog, work_order)
        self.loops = {robot: RobotLoop(site.robots[robot], queues.get(robot, []), ctx) for robot in sorted(site.robots)}
        self.links = {robot: LinkMonitor(robot, site.heartbeat_ticks, site.missed_beats) for robot in self.loops}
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
            if isinstance(message, Heartbeat):
                event = self.links[message.robot].heartbeat(tick, message.tick)
                if event is not None:
                    self._link_event(message.robot, event)
            elif isinstance(message, Response):
                self.loops[message.robot].on_response(tick, message)
            elif isinstance(message, JournalEntry):
                self.loops[message.robot].on_journal(tick, message)
        for robot, monitor in self.links.items():
            for event in monitor.check(tick):
                self._link_event(robot, event)
        out: list[Message] = []
        for robot, loop in self.loops.items():
            if self.links[robot].up:
                loop.advance(tick, out)
        return out

    def _link_event(self, robot: str, event: LinkEvent) -> None:
        loop = self.loops[robot]
        if event.kind == "MISS":
            self.log.event(event.tick, robot, "HB_MISS", missed=event.missed, of=self.links[robot].missed_beats,
                           due=seconds(event.due), last_rx=seconds(event.last_rx))
        elif event.kind == "DOWN":
            self.log.event(event.tick, robot, "LINK", state="DOWN", missed=event.missed, last_rx=seconds(event.last_rx),
                           last_sent=None if event.last_sent is None else seconds(event.last_sent))
            loop.on_link_down(event.tick)
        else:
            self.log.event(event.tick, robot, "LINK", state="UP", first=event.first, sent=seconds(event.sent),
                           silent_since=None if event.first else seconds(event.last_rx))
            loop.on_link_up(event.tick, event.sent)
