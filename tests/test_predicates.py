"""Predicate semantics shared by the executor and the orchestrator."""

import dataclasses
import unittest

from fleet.catalog import load_catalog, validate
from fleet.catalog.predicates import FieldRef, hold_ticks, holds, reads


def lookup(values):
    """value(ref) from a {(subject, field): value} table."""
    return lambda ref: values[(ref.subject, ref.field)]


class ReadsTest(unittest.TestCase):
    def test_fields_each_predicate_reads(self):
        self.assertEqual([FieldRef("box", "place")], reads({"pred": "at", "object": "box", "place": "p"}, "LG"))
        self.assertEqual([FieldRef("LG", "holding")], reads({"pred": "hand_empty"}, "LG"))
        self.assertEqual(
            [FieldRef("box", "place"), FieldRef("box", "pose_error_mm"), FieldRef("box", "pose_error_deg")],
            reads({"pred": "pose_within", "object": "box", "target": "s", "tol_mm": 10, "tol_deg": 3}, "LG"),
        )
        self.assertEqual(
            [FieldRef("S4", "torque_nm", "tool_controller")],
            reads({"pred": "measure_in_range", "quantity": "torque_nm", "target": "S4", "min": 1, "source": "tool_controller"}, "MF"),
        )


class HoldsTest(unittest.TestCase):
    def test_place_and_hand(self):
        values = lookup({("box", "place"): "conveyor", ("LG", "holding"): None})
        self.assertTrue(holds({"pred": "at", "object": "box", "place": "conveyor"}, "LG", values))
        self.assertFalse(holds({"pred": "at", "object": "box", "place": "cage", "negate": False}, "LG", values))
        self.assertTrue(holds({"pred": "at", "object": "box", "place": "cage", "negate": True}, "LG", values))
        self.assertTrue(holds({"pred": "hand_empty"}, "LG", values))
        self.assertFalse(holds({"pred": "in_hand", "object": "box"}, "LG", values))

    def test_range_bounds_are_inclusive_and_one_sided_ranges_work(self):
        pred = {"pred": "measure_in_range", "quantity": "torque_nm", "target": "S4", "min": 1.08, "max": 1.32}
        for torque, expected in ((1.08, True), (1.32, True), (1.2, True), (1.07, False), (0.7, False)):
            self.assertEqual(expected, holds(pred, "MF", lookup({("S4", "torque_nm"): torque})), torque)
        at_least = {"pred": "measure_in_range", "quantity": "coverage_pct", "target": "t", "min": 95}
        self.assertTrue(holds(at_least, "HT", lookup({("t", "coverage_pct"): 99.0})))

    def test_a_missing_number_never_satisfies_a_range(self):
        pred = {"pred": "measure_in_range", "quantity": "torque_nm", "target": "S4", "max": 1.08}
        self.assertFalse(holds(pred, "MF", lookup({("S4", "torque_nm"): None})))
        self.assertFalse(holds(pred, "MF", lookup({("S4", "torque_nm"): True})))

    def test_pose_needs_the_right_place_and_both_errors_in_tolerance(self):
        pred = {"pred": "pose_within", "object": "box", "target": "slot", "tol_mm": 10, "tol_deg": 3}

        def values(place, mm, deg):
            return lookup({("box", "place"): place, ("box", "pose_error_mm"): mm, ("box", "pose_error_deg"): deg})

        self.assertTrue(holds(pred, "LG", values("slot", 2.5, 0.8)))
        self.assertFalse(holds(pred, "LG", values("slot", 12.0, 0.8)))
        self.assertFalse(holds(pred, "LG", values("other", 2.5, 0.8)))

    def test_stable_needs_a_hold_time(self):
        pred = {"pred": "stable", "object": "box", "seconds": 2}
        self.assertTrue(holds(pred, "LG", lookup({("box", "moving"): False})))
        self.assertEqual(20, hold_ticks(pred))
        self.assertEqual(0, hold_ticks({"pred": "hand_empty"}))


class EvidenceRuleTest(unittest.TestCase):
    def test_flags_a_condition_no_evidence_sensor_can_report(self):
        catalog = load_catalog()
        skills = dict(catalog.skills)
        skills["stack"] = dataclasses.replace(skills["stack"], evidence=("barcode_scanner",))
        issues = validate(dataclasses.replace(catalog, skills=skills))
        self.assertIn("evidence", {issue.rule for issue in issues})

    def test_flags_a_source_no_sensor_type_matches(self):
        catalog = load_catalog()
        sensors = {name: s for name, s in catalog.sensors.items() if name != "tool_controller"}
        rules = {issue.rule for issue in validate(dataclasses.replace(catalog, sensors=sensors))}
        self.assertIn("evidence", rules)


if __name__ == "__main__":
    unittest.main()
