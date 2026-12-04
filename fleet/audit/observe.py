"""Could a claim have been decided from the sensors at the time? The ideal observer.

A predicate judged from sensor types `kinds` over the window [since, until] is
    undecidable    when no allowed sensor reports a field it reads, or no sample of
                   that field taken in the window was both visible (not occluded) and
                   delivered (its link up when sent and when it would arrive);
    maybe          when a measured true value lies within twice the sensor's error of a
                   bound: a reading's error interval may then straddle the bound;
    decidable      otherwise.
An UNCLEAR verdict is justified when the ideal observer, treating every undecidable
and maybe predicate as unknown, could not decide either (docs/stage-6.md).
"""

from __future__ import annotations

from collections.abc import Sequence

from fleet.catalog import Catalog, Predicate
from fleet.catalog.predicates import FieldRef, reads
from fleet.catalog.report import predicate_text
from fleet.protocol import seconds, ticks
from fleet.site import Site

from .hidden import HiddenWorld, Links, Occlusion

YES, MAYBE, NO = "yes", "maybe", "no"


def classify(post: str, pre: str) -> str:
    """The step outcome from three-valued post and pre ('T', 'F', 'U'), as verifier.classify at the deadline."""
    if post == "T":
        return "DONE"
    if post == "F" and pre in ("T", "F"):
        return "RETRYABLE" if pre == "T" else "CHANGED"
    return "UNCLEAR"


class Observer:
    def __init__(self, catalog: Catalog, site: Site, world: HiddenWorld, occlusions: list[Occlusion], links: Links):
        self.catalog = catalog
        self.site = site
        self.world = world
        self.occlusions = occlusions
        self.links = links

    def ideal(self, preds: Sequence[Predicate], robot: str, kinds: Sequence[str], since: int,
              until: int) -> tuple[str, list[tuple[str, str]]]:
        """'T', 'F' or 'U' as the ideal observer sees the conjunction, and (predicate, why) for the
        parts it could not decide."""
        values, reasons = [], []
        for pred in preds:
            decidable, why = self.decidable(pred, robot, kinds, since, until)
            if decidable == YES:
                values.append("T" if self.world.holds(pred, robot, until) else "F")
            else:
                values.append("U")
                reasons.append((predicate_text(pred), why))
        if "F" in values:
            return "F", reasons
        return ("T" if all(v == "T" for v in values) else "U"), reasons

    def decidable(self, pred: Predicate, robot: str, kinds: Sequence[str], since: int, until: int) -> tuple[str, str]:
        for ref in reads(pred, robot):
            usable = self._usable(ref, kinds)
            if not usable:
                return NO, f"{ref.subject}.{ref.field}를 보고하는 허용 센서 없음"
            misses = [self._miss(robot, ref, kind, since, until) for kind in usable]
            if all(misses):
                where = ", ".join(f"{kind} {miss}" for kind, miss in zip(usable, misses))
                return NO, f"{ref.subject}.{ref.field}: {seconds(since)}~{seconds(until)}초 {where}"
        near = self._near_bound(pred, robot, kinds, until)
        return (MAYBE, near) if near else (YES, "")

    def _usable(self, ref: FieldRef, kinds: Sequence[str]) -> list[str]:
        return [k for k in kinds if ref.field in self.catalog.sensors[k].fields and ref.source in (None, k)]

    def _miss(self, robot: str, ref: FieldRef, kind: str, since: int, until: int) -> str:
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

    def _near_bound(self, pred: Predicate, robot: str, kinds: Sequence[str], t: int) -> str:
        if pred["pred"] == "measure_in_range":
            [ref] = reads(pred, robot)
            pairs = [(ref, pred.get("min")), (ref, pred.get("max"))]
        elif pred["pred"] == "pose_within":
            _, mm, deg = reads(pred, robot)
            pairs = [(mm, pred["tol_mm"]), (deg, pred["tol_deg"])]
        else:
            return ""
        for ref, bound in pairs:
            value = self.world.value(ref.subject, ref.field, t)
            if bound is None or isinstance(value, bool) or not isinstance(value, (int, float)):
                continue
            error = max((self.catalog.sensors[k].noise.get(ref.field, 0) for k in self._usable(ref, kinds)), default=0)
            if error and abs(value - bound) <= 2 * error:
                return (f"{ref.subject}.{ref.field} 참값 {value}, 기준 {bound}에서의 차이 {round(abs(value - bound), 6)}"
                        f" ≤ 측정 오차 ±{error}의 2배")
        return ""


def explain(reasons: Sequence[tuple[str, str]]) -> str:
    """One clause per distinct reason, naming the predicates it applies to."""
    grouped: dict[str, list[str]] = {}
    for pred, why in reasons:
        grouped.setdefault(why, []).append(pred)
    return "; ".join(f"{', '.join(preds)}: {why}" for why, preds in grouped.items())
