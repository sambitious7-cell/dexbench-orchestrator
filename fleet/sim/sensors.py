"""Sensors turn the hidden world into observations.

Each sensor sees the subjects in its robot's cell and reports the fields its type
can measure (catalog/sensors.toml). A subject listed in `hidden` is reported as not
visible, with no fields; occlusion faults use this from stage 4.

Measurement error is within the sensor type's noise amount, in steps of 0.001. It
is computed from a hash of (seed, sensor, subject, field, true value), not drawn
from a shared random stream:
  - a change in one subject never shifts the error of another, so two scenarios
    stay byte-identical until their worlds diverge;
  - measuring the same value again gives the same reading, so waiting does not
    resolve a reading that sits within the error of a bound (docs/stage-3.md).
"""

from __future__ import annotations

import zlib
from collections.abc import Collection
from typing import Any

from fleet.catalog import SensorType
from fleet.protocol import Observation, SubjectView, ticks

from .world import World


class Sensor:
    def __init__(self, robot: str, spec: SensorType, seed: int):
        self.robot = robot
        self.spec = spec
        self.id = f"{robot}.{spec.name}"
        self.period = ticks(spec.period_s)
        self.seed = seed

    @property
    def path(self) -> str:
        return self.spec.path

    def observe(self, tick: int, world: World, hidden: Collection[str] = ()) -> Observation | None:
        if tick % self.period:
            return None
        views = []
        for subject in world.subjects_in(self.robot):
            if subject in hidden:
                views.append(SubjectView(subject, False))
                continue
            fields = {
                name: self._measure(subject, name, world.get(subject, name))
                for name in self.spec.fields
                if world.has(subject, name)
            }
            if fields:
                views.append(SubjectView(subject, True, fields))
        return Observation(self.id, self.spec.name, self.robot, tick, tuple(views))

    def _measure(self, subject: str, field: str, value: Any) -> Any:
        amount = self.spec.noise.get(field, 0)
        if not amount or isinstance(value, bool) or not isinstance(value, (int, float)):
            return value
        return round(value + error_offset(self.seed, self.id, subject, field, value, amount), 3)


def error_offset(seed: int, sensor_id: str, subject: str, field: str, value: float, amount: float) -> float:
    """The measurement error a sensor adds to a true value, within plus or minus amount."""
    steps = round(amount * 1000)
    digest = zlib.crc32(f"{seed}|{sensor_id}|{subject}|{field}|{value!r}".encode())
    return (digest % (2 * steps + 1) - steps) / 1000
