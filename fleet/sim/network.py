"""Message delivery between the orchestrator and the executor.

Every message takes `latency` ticks. A message travels over one link:
    robot link  commands, responses, heartbeats, journal queries and entries,
                and robot-mounted sensor data
    cell network  fixed cell sensors (cameras, scanners)
A message is dropped if its link is down when it is sent or when it would arrive.
Link cuts are scheduled by faults and applied at the start of their tick, before
that tick's deliveries; nothing is buffered or re-sent by the network.
"""

from __future__ import annotations

import heapq
from collections.abc import Callable
from dataclasses import dataclass, field

from fleet.jsonlog import JsonlLog
from fleet.protocol import Command, Heartbeat, Message, Observation, seconds

ROBOT, CELL, OPERATOR = "robot", "cell", "operator"
STATION = (OPERATOR, "station")  # the remote operator's station; no fault cuts it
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
        self.up[STATION] = True
        self._queue: list[_InFlight] = []
        self._seq = 0
        self._changes: list[tuple[int, int, str, str, bool, str]] = []  # (tick, seq, path, robot, up, cause)
        self.on_command_sent: Callable[[int, Command], None] | None = None

    def set_link(self, tick: int, path: str, robot: str, up: bool, cause: str = "") -> None:
        if self.up[(path, robot)] != up:
            self.up[(path, robot)] = up
            self.truth.write({"t": seconds(tick), "robot": robot, "kind": "LINK", "path": path, "up": up, "cause": cause})

    def schedule_cut(self, start: int, down: int, path: str, robot: str, cause: str) -> None:
        """The link goes down at tick `start` and comes back at `start + down`."""
        for tick, up in ((start, False), (start + down, True)):
            self._changes.append((tick, self._seq, path, robot, up, cause))
            self._seq += 1
        self._changes.sort()

    def send_down(self, tick: int, message: Message) -> None:
        """From the orchestrator to a robot."""
        if isinstance(message, Command) and self.on_command_sent is not None:
            self.on_command_sent(tick, message)
        self._send(tick, TO_ROBOT, self._link(message), message)

    def send_up(self, tick: int, message: Message, path: str = ROBOT) -> None:
        """From a robot, a sensor or the operator to the orchestrator."""
        self._send(tick, TO_ORCHESTRATOR, self._link(message, path), message)

    @staticmethod
    def _link(message: Message, path: str = ROBOT) -> tuple[str, str]:
        if message.channel == "operator":
            return STATION
        return (path if isinstance(message, Observation) else ROBOT, message.robot)

    def deliver(self, tick: int) -> tuple[list[Message], list[Message]]:
        while self._changes and self._changes[0][0] <= tick:
            _, _, path, robot, up, cause = self._changes.pop(0)
            self.set_link(tick, path, robot, up, cause)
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
        if isinstance(message, (Observation, Heartbeat)):
            return  # periodic; logging every lost one adds noise, not information
        self.truth.write({
            "t": seconds(tick), "robot": message.robot, "kind": "DROP",
            "message": type(message).__name__, "cmd_id": getattr(message, "cmd_id", None), "why": why,
        })
