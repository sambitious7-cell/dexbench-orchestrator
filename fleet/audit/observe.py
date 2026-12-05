"""Could a claim have been decided from the sensors at the time? The ideal observer.

A predicate judged from sensor types `kinds` over the window [since, until] is
    undecidable    when no allowed sensor reports a field it reads, or no sample of
                   that field taken in the window was both visible (not occluded) and
                   delivered (its link up when sent and when it would arrive);
    maybe          when a measured value's error interval straddles a bound. The audit
                   uses the reading the orchestrator logged, r ± the sensor's error,
                   once that reading has been checked against the hidden value. Only
                   when no such reading was logged does it fall back to a conservative
                   allowance: the true value within twice the sensor's error of the
                   bound, the widest gap at which a reading's interval can straddle it;
    decidable      otherwise.
An UNCLEAR verdict is justified when the ideal observer, treating every undecidable
and maybe predicate as unknown, could not decide either (docs/decisions.md D-46).

The same module checks logged evidence: each reading against the hidden value at its
sample time, what each item's readings support (TRUE, FALSE or UNKNOWN), and each
"hidden" claim against the occlusions the executor recorded.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from fleet.catalog import Catalog, Predicate
from fleet.catalog.predicates import FieldRef, holds, reads
from fleet.catalog.report import predicate_text
from fleet.protocol import seconds, ticks
from fleet.site import Site

from .hidden import HiddenWorld, Links, Occlusion

YES, MAYBE, NO = "yes", "maybe", "no"
MEASURED = ("measure_in_range", "pose_within")
ROUNDING = 0.0005  # sensors round readings to 0.001
Readings = dict[tuple[str, str], tuple[Any, float]]  # (subject, field) -> (logged value, sensor error)


def classify(post: str, pre: str) -> str:
    """The step outcome from three-valued post and pre ('T', 'F', 'U'), as verifier.classify at the deadline."""
    if post == "T":
        return "DONE"
    if post == "F" and pre in ("T", "F"):
        return "RETRYABLE" if pre == "T" else "CHANGED"
    return "UNCLEAR"


def sensor_kind(sensor_id: str) -> str:
    """Sensor ids are '<robot>.<sensor type>'."""
    return sensor_id.split(".", 1)[1]


def number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def measured_truth(pred: Predicate, robot: str, readings: Readings) -> str:
    """'T', 'F' or 'U' of measure_in_range or pose_within from logged readings and their error
    intervals. The audit's own copy of the rule in fleet/orchestrator/evaluate.py (D-23)."""
    if pred["pred"] == "measure_in_range":
        [ref] = reads(pred, robot)
        value, error = readings[(ref.subject, ref.field)]
        least, most = pred.get("min"), pred.get("max")
        if not number(value):
            result = "F"
        else:
            low, high = round(value - error, 6), round(value + error, 6)
            if (least is None or low >= least) and (most is None or high <= most):
                result = "T"
            elif (least is not None and high < least) or (most is not None and low > most):
                result = "F"
            else:
                result = "U"
    else:
        place, *errors = reads(pred, robot)
        result = "T" if readings[(place.subject, place.field)][0] == pred["target"] else "F"
        for ref, tolerance in zip(errors, (pred["tol_mm"], pred["tol_deg"])):
            if result == "F":
                break
            value, error = readings[(ref.subject, ref.field)]
            if not number(value) or round(value - error, 6) > tolerance:
                result = "F"
            elif round(value + error, 6) > tolerance:
                result = "U"
    if pred.get("negate") and result != "U":
        result = "F" if result == "T" else "T"
    return result


def supported(pred: Predicate, robot: str, readings: Readings) -> str:
    """What the logged readings support for one predicate: 'T', 'F' or 'U'."""
    if pred["pred"] in MEASURED:
        return measured_truth(pred, robot, readings)
    return "T" if holds(pred, robot, lambda ref: readings[(ref.subject, ref.field)][0]) else "F"


def explain(reasons: Sequence[tuple[str, str]]) -> str:
    """One clause per distinct reason, naming the predicates it applies to."""
    grouped: dict[str, list[str]] = {}
    for pred, why in reasons:
        grouped.setdefault(why, []).append(pred)
    return "; ".join(f"{', '.join(preds)}: {why}" for why, preds in grouped.items())


class Observer:
    def __init__(self, catalog: Catalog, site: Site, world: HiddenWorld, occlusions: list[Occlusion], links: Links):
        self.catalog = catalog
        self.site = site
        self.world = world
        self.occlusions = occlusions
        self.links = links

    def ideal(self, preds: Sequence[Predicate], robot: str, kinds: Sequence[str], since: int, until: int,
              readings: Readings | None = None) -> tuple[str, list[tuple[str, str]]]:
        """'T', 'F' or 'U' as the ideal observer sees the conjunction at `until`, and (predicate, why)
        for the parts it could not decide. `readings` are logged readings already checked against
        the hidden state."""
        values, reasons = [], []
        for pred in preds:
            decidable, why = self.decidable(pred, robot, kinds, since, until, readings or {})
            if decidable == YES:
                values.append("T" if self.world.holds(pred, robot, until) else "F")
            else:
                values.append("U")
                reasons.append((predicate_text(pred), why))
        if "F" in values:
            return "F", reasons
        return ("T" if all(v == "T" for v in values) else "U"), reasons

    def decidable(self, pred: Predicate, robot: str, kinds: Sequence[str], since: int, until: int,
                  readings: Readings) -> tuple[str, str]:
        for ref in reads(pred, robot):
            usable = self.usable(ref, kinds)
            if not usable:
                return NO, f"{ref.subject}.{ref.field}를 보고하는 허용 센서 없음"
            misses = [self.miss(robot, ref, kind, since, until) for kind in usable]
            if all(misses):
                where = ", ".join(f"{kind} {miss}" for kind, miss in zip(usable, misses))
                return NO, f"{ref.subject}.{ref.field}: {seconds(since)}~{seconds(until)}초 {where}"
        near = self.near_bound(pred, robot, kinds, until, readings)
        return (MAYBE, near) if near else (YES, "")

    def usable(self, ref: FieldRef, kinds: Sequence[str]) -> list[str]:
        return [k for k in kinds if ref.field in self.catalog.sensors[k].fields and ref.source in (None, k)]

    def error_of(self, kind: str, field: str) -> float:
        return self.catalog.sensors[kind].noise.get(field, 0)

    def miss(self, robot: str, ref: FieldRef, kind: str, since: int, until: int) -> str:
        """'' if some sample of the field from this sensor type was visible and delivered in the
        window; otherwise why none was."""
        spec = self.catalog.sensors[kind]
        period, latency = ticks(spec.period_s), self.site.latency_ticks
        first, last = since + (-since) % period, until - latency
        if first > last or not self.world.has(ref.subject, ref.field, until):
            return "표본 없음"
        hidden = 0
        for t in range(first, last + 1, period):
            if not (self.links.up(spec.path, robot, t) and self.links.up(spec.path, robot, t + latency)):
                continue
            if any(o.hides(robot, ref.subject, kind, t) for o in self.occlusions):
                hidden += 1
                continue
            return ""
        return "가려짐" if hidden else "링크 단절로 도착 안 함"

    def near_bound(self, pred: Predicate, robot: str, kinds: Sequence[str], t: int, readings: Readings) -> str:
        """Why a measured predicate may not be decidable at t; '' if it is."""
        for ref, side, bound in bounds(pred, robot):
            reading = readings.get((ref.subject, ref.field))
            if reading is not None and number(reading[0]):
                value, error = reading
                low, high = round(value - error, 6), round(value + error, 6)
                if (low < bound <= high) if side == "min" else (low <= bound < high):
                    return f"{ref.subject}.{ref.field} 관측값 {value} ± {error} = [{low}, {high}]가 기준 {bound}에 걸침"
                continue
            true_value = self.world.value(ref.subject, ref.field, t)
            error = max((self.error_of(k, ref.field) for k in self.usable(ref, kinds)), default=0)
            if error and number(true_value) and abs(true_value - bound) <= 2 * error:
                return (f"{ref.subject}.{ref.field}: 근거 관측값이 없어 보수적 허용 범위 적용, 참값 {true_value}가 "
                        f"기준 {bound}에서 측정 오차 ±{error}의 2배 이내")
        return ""

    def consistent(self, reading: dict[str, Any]) -> str:
        """'' when a logged reading agrees with the hidden value at its sample time, within the
        sensor's error; otherwise how it differs."""
        kind = sensor_kind(reading["sensor"])
        if kind not in self.catalog.sensors:
            return f"{reading['sensor']}: 카탈로그에 없는 센서"
        truth = self.world.value(reading["subject"], reading["field"], ticks(reading["t"]))
        value, error = reading["value"], self.error_of(kind, reading["field"])
        if number(value) and number(truth) and error:
            if abs(value - truth) <= error + ROUNDING + 1e-9:
                return ""
            return f"{reading['subject']}.{reading['field']}={value} [{reading['sensor']} {reading['t']}]: 참값 {truth} ± {error} 밖"
        if value == truth:
            return ""
        return f"{reading['subject']}.{reading['field']}={value} [{reading['sensor']} {reading['t']}]: 참값은 {truth}"

    def hidden_claim(self, pred: Predicate, robot: str, kinds: Sequence[str], since: int, until: int) -> str:
        """'' when a logged 'hidden' unknown is true: for some field the predicate reads, no allowed
        sensor delivered a visible sample in the window and one delivered a hidden one."""
        for ref in reads(pred, robot):
            misses = [self.miss(robot, ref, kind, since, until) for kind in self.usable(ref, kinds)]
            if misses and all(misses) and "가려짐" in misses:
                return ""
        return f"{seconds(since)}~{seconds(until)}초에 가려진 표본이 없거나 보이는 표본이 도착함"

    def no_sensor_claim(self, pred: Predicate, robot: str, kinds: Sequence[str]) -> str:
        if any(not self.usable(ref, kinds) for ref in reads(pred, robot)):
            return ""
        return "허용 센서가 모든 필드를 보고할 수 있음"


def bounds(pred: Predicate, robot: str) -> list[tuple[FieldRef, str, float]]:
    """(field, 'min' or 'max', bound) for every bound a measured predicate compares against."""
    if pred["pred"] == "measure_in_range":
        [ref] = reads(pred, robot)
        return [(ref, side, pred[side]) for side in ("min", "max") if pred.get(side) is not None]
    if pred["pred"] == "pose_within":
        _, mm, deg = reads(pred, robot)
        return [(mm, "max", pred["tol_mm"]), (deg, "max", pred["tol_deg"])]
    return []
