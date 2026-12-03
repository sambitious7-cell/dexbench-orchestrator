"""Messages between the orchestrator and the executor.

At run time the two sides share nothing but these messages. Times are integer
ticks of 0.1 s; a message's `tick` is when its sender produced it.

Channels (docs/decisions.md D-13):
    control  Command, Response, Heartbeat: between the orchestrator and one robot
    data     Observation: from a sensor. Robot-mounted sensors use the robot's link,
             fixed cell sensors use the cell network (catalog/sensors.toml, path)
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, ClassVar

TICK_S = 0.1

# Response.status
ACCEPTED = "ACCEPTED"  # the robot started the command
SUCCEEDED = "SUCCEEDED"  # the robot finished the command and believes it worked
FAILED = "FAILED"  # the robot stopped the command and knows it did not work


@dataclass(frozen=True)
class Command:
    """Run one skill. The robot runs a given cmd_id at most once.

    A cmd_id names one execution. A retry is a new execution with a new cmd_id and
    the next attempt number; only a re-send of the same execution reuses the id.
    The variant names how the robot should do it differently (catalog retry.variants).
    """

    channel: ClassVar[str] = "control"
    cmd_id: str
    robot: str
    task_run: str
    step: int
    skill: str
    args: dict[str, Any]
    tick: int
    attempt: int = 1
    variant: str | None = None


@dataclass(frozen=True)
class Response:
    """What the robot knows about a command from its own state, not what happened to the object."""

    channel: ClassVar[str] = "control"
    cmd_id: str
    robot: str
    status: str
    tick: int
    reason: str = ""
    signals: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Heartbeat:
    channel: ClassVar[str] = "control"
    robot: str
    seq: int
    tick: int


@dataclass(frozen=True)
class SubjectView:
    """One subject as a sensor saw it. A hidden subject has visible=False and no fields."""

    subject: str
    visible: bool
    fields: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Observation:
    channel: ClassVar[str] = "data"
    sensor: str  # sensor id, "<robot>.<type>", e.g. "MF.tool_controller"
    kind: str  # sensor type in catalog/sensors.toml
    robot: str  # the robot whose cell the sensor belongs to
    tick: int
    views: tuple[SubjectView, ...]


Message = Command | Response | Heartbeat | Observation


def to_dict(message: Message) -> dict[str, Any]:
    return {"type": type(message).__name__, **asdict(message)}


def seconds(tick: int) -> float:
    return round(tick * TICK_S, 1)


def ticks(seconds_: float) -> int:
    return round(seconds_ / TICK_S)
