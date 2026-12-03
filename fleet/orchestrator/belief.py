"""The orchestrator's picture of the world, built from observations only.

Sending a command or receiving "SUCCEEDED" does not change the belief; only an
observation does. For every (subject, field) the belief keeps each sensor's latest
reading and how long that sensor has reported the same value. It also remembers
when each sensor last looked at each subject and whether the subject was visible.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from typing import Any

from fleet.protocol import Observation

WAITING = "waiting"  # no allowed sensor has reported the field since the given tick
OCCLUDED = "occluded"  # an allowed sensor looked after the given tick, but the subject was hidden


@dataclass(frozen=True)
class Reading:
    value: Any
    tick: int  # when the sensor sampled it
    since: int  # first tick of the current unbroken run of this value from this sensor
    sensor: str
    kind: str


class Belief:
    def __init__(self) -> None:
        self._readings: dict[tuple[str, str], dict[str, Reading]] = {}
        self._looked: dict[tuple[str, str], tuple[int, bool]] = {}  # (subject, sensor) -> (tick, visible)
        self._kind: dict[str, str] = {}

    def ingest(self, observation: Observation) -> None:
        sensor = observation.sensor
        self._kind[sensor] = observation.kind
        for view in observation.views:
            self._looked[(view.subject, sensor)] = (observation.tick, view.visible)
            if not view.visible:
                continue
            for field, value in view.fields.items():
                by_sensor = self._readings.setdefault((view.subject, field), {})
                previous = by_sensor.get(sensor)
                unchanged = previous is not None and previous.value == value and type(previous.value) is type(value)
                since = previous.since if unchanged else observation.tick
                by_sensor[sensor] = Reading(value, observation.tick, since, sensor, observation.kind)

    def lookup(self, subject: str, field: str, kinds: Collection[str], since: int) -> Reading | str:
        """The newest reading at or after `since` from a sensor of an allowed kind,
        or OCCLUDED / WAITING when there is none."""
        best: Reading | None = None
        for sensor in sorted(self._readings.get((subject, field), {})):
            reading = self._readings[(subject, field)][sensor]
            if reading.kind in kinds and reading.tick >= since and (best is None or reading.tick > best.tick):
                best = reading
        if best is not None:
            return best
        for (looked_subject, sensor), (tick, visible) in sorted(self._looked.items()):
            if looked_subject == subject and self._kind.get(sensor) in kinds and tick >= since and not visible:
                return OCCLUDED
        return WAITING
