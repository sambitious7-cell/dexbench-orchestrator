"""Message delivery between the orchestrator and the executor.

Every message takes `latency` ticks. A message travels over one link:
    robot link  commands, responses, heartbeats, and robot-mounted sensor data
    cell network  fixed cell sensors (cameras, scanners)
A message is dropped if its link is down when it is sent or when it would arrive.
All links stay up until stage 4 adds link faults.
"""

from __future__ import annotations

import heapq
from dataclasses import dataclass, field

from fleet.jsonlog import JsonlLog
from fleet.protocol import Message, Observation, seconds

ROBOT, CELL = "robot", "cell"
TO_ROBOT, TO_ORCHESTRATOR = "to_robot", "to_orchestrator"


@dataclass(order=True)
class _InFlight:
    arrive_at: int
    seq: int
    direction: str = field(compare=False)
    link: tuple[str, str] = field(compare=False)  # (ROBOT or CELL, robot id)
    message: Message = field(compare=False)


class Network:
    def __init__(self, robots: list[str], latency_ticks: int, truth: JsonlLog):
        self.latency = latency_ticks
        self.truth = truth
        self.up: dict[tuple[str, str], bool] = {}
        for robot in robots:
            self.up[(ROBOT, robot)] = True
            self.up[(CELL, robot)] = True
        self._queue: list[_InFlight] = []
        self._seq = 0

    def set_link(self, tick: int, path: str, robot: str, up: bool) -> None:
        if self.up[(path, robot)] != up:
            self.up[(path, robot)] = up
            self.truth.write({"t": seconds(tick), "robot": robot, "kind": "LINK", "path": path, "up": up})

    def send_down(self, tick: int, message: Message) -> None:
        """From the orchestrator to a robot."""
        self._send(tick, TO_ROBOT, (ROBOT, message.robot), message)

    def send_up(self, tick: int, message: Message, path: str = ROBOT) -> None:
        """From a robot or sensor to the orchestrator."""
        link = (path if isinstance(message, Observation) else ROBOT, message.robot)
        self._send(tick, TO_ORCHESTRATOR, link, message)

    def deliver(self, tick: int) -> tuple[list[Message], list[Message]]:
        to_robots: list[Message] = []
        to_orchestrator: list[Message] = []
        while self._queue and self._queue[0].arrive_at <= tick:
            item = heapq.heappop(self._queue)
            if not self.up[item.link]:
                self._drop(tick, item, "link down on arrival")
                continue
            (to_robots if item.direction == TO_ROBOT else to_orchestrator).append(item.message)
        return to_robots, to_orchestrator

    def _send(self, tick: int, direction: str, link: tuple[str, str], message: Message) -> None:
        item = _InFlight(tick + self.latency, self._seq, direction, link, message)
        self._seq += 1
        if not self.up[link]:
            self._drop(tick, item, "link down on send")
            return
        heapq.heappush(self._queue, item)

    def _drop(self, tick: int, item: _InFlight, why: str) -> None:
        message = item.message
        if isinstance(message, Observation):
            return  # observations are periodic; logging every lost one adds noise, not information
        self.truth.write({
            "t": seconds(tick), "robot": message.robot, "kind": "DROP",
            "message": type(message).__name__, "cmd_id": getattr(message, "cmd_id", None), "why": why,
        })
