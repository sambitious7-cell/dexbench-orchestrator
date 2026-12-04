"""Link supervision from heartbeats, on the orchestrator's own clock (docs/stage-4.md, 확정 1).

r is the tick the last heartbeat was *received*. The k-th heartbeat after it is
missed once more than k periods have passed with none arriving, so miss k is
recorded at r + k*P + 1 tick, and the link is DOWN at the last allowed miss:
r + missed_beats*P + 1 tick (1.6 s with P = 0.5 s and three misses). A
heartbeat's own tick is the robot's clock; it is logged, never compared with ours.

Start grace: before the first heartbeat, r is the start tick, so the link cannot
go DOWN before the robot had the full allowance to report. One heartbeat while
DOWN brings the link back UP.
"""

from __future__ import annotations

from dataclasses import dataclass

STARTING, UP, DOWN = "STARTING", "UP", "DOWN"


@dataclass(frozen=True)
class LinkEvent:
    kind: str  # MISS, DOWN or UP
    tick: int
    missed: int = 0
    due: int | None = None  # when the missed heartbeat was due (MISS)
    last_rx: int | None = None
    last_sent: int | None = None
    sent: int | None = None  # robot clock tick of the heartbeat that brought the link UP
    first: bool = False  # the first heartbeat ever


class LinkMonitor:
    def __init__(self, robot: str, period: int, missed_beats: int, start: int = 0):
        self.robot = robot
        self.period = period
        self.missed_beats = missed_beats
        self.state = STARTING
        self.last_rx = start
        self.last_sent: int | None = None
        self.missed = 0

    @property
    def up(self) -> bool:
        return self.state != DOWN

    def heartbeat(self, tick: int, sent: int) -> LinkEvent | None:
        """A heartbeat arrived at `tick` (ours); the robot made it at `sent` (its clock)."""
        previous, previous_rx = self.state, self.last_rx
        self.last_rx, self.last_sent, self.missed = tick, sent, 0
        if previous == UP:
            return None
        self.state = UP
        return LinkEvent("UP", tick, last_rx=previous_rx, sent=sent, first=previous == STARTING)

    def check(self, tick: int) -> list[LinkEvent]:
        """Misses and the DOWN transition due by `tick`. Call after this tick's heartbeats."""
        if self.state == DOWN:
            return []
        events = []
        overdue = (tick - self.last_rx - 1) // self.period  # heartbeats more than a period late
        while self.missed < min(overdue, self.missed_beats):
            self.missed += 1
            events.append(LinkEvent("MISS", tick, self.missed, self.last_rx + self.missed * self.period,
                                    self.last_rx, self.last_sent))
        if self.missed >= self.missed_beats:
            self.state = DOWN
            events.append(LinkEvent("DOWN", tick, self.missed, last_rx=self.last_rx, last_sent=self.last_sent))
        return events
