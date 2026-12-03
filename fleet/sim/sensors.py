"""Sensors turn the hidden world into observations.

Each sensor sees the subjects in its robot's cell and reports the fields its type
can measure (catalog/sensors.toml). A subject listed in `hidden` is reported as not
visible, with no fields; occlusion faults use this from stage 4.

Noise is uniform within the sensor type's noise amount, in steps of 0.001. It is
computed from a hash of (seed, sensor, subject, field, tick), not drawn from a
shared random stream, so a change in one subject never shifts the noise of
another. That keeps two scenarios byte-identical until their worlds diverge.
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
                name: self._measure(subject, name, world.get(subject, name), tick)
                for name in self.spec.fields
                if world.has(subject, name)
            }
            if fields:
                views.append(SubjectView(subject, True, fields))
        return Observation(self.id, self.spec.name, self.robot, tick, tuple(views))

    def _measure(self, subject: str, field: str, value: Any, tick: int) -> Any:
        amount = self.spec.noise.get(field, 0)
        if not amount or isinstance(value, bool) or not isinstance(value, (int, float)):
            return value
        steps = round(amount * 1000)
        digest = zlib.crc32(f"{self.seed}|{self.id}|{subject}|{field}|{tick}".encode())
        offset = digest % (2 * steps + 1) - steps
        return round(value + offset / 1000, 3)
