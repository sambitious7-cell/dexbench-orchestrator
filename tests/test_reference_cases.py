"""Reference cases for the definitions the audit shares with both sides (docs/decisions.md D-47).

The audit checks the flow independently, but it uses the same predicate meaning
(fleet.catalog.predicates.holds), argument binding (expand_steps, expand_predicates)
and condition text (predicate_text) as the orchestrator and the executor. A mistake in
those would be made identically on every side and pass the audit. These cases are
written out by hand from the task files and the predicate definitions, so they check
the shared code against an oracle that does not run it.
"""

import unittest

from fleet.catalog import expand_predicates, expand_steps, load_catalog, render_instruction
from fleet.catalog.predicates import holds
from fleet.catalog.report import predicate_text

CATALOG = load_catalog()
TORQUE = {"torque_nm": 1.2, "torque_min": 1.08, "torque_max": 1.32}


def world(**fields):
    """value(ref) from keyword arguments named <subject>__<field>; anything else is None (not reported)."""
    table = {tuple(key.split("__")): value for key, value in fields.items()}
    return lambda ref: table.get((ref.subject, ref.field))


class PredicateMeaningTest(unittest.TestCase):
    def check(self, pred, robot, cases):
        for values, expected in cases:
            self.assertIs(expected, holds(pred, robot, world(**values)), (pred, values))

    def test_place_and_hand(self):
        self.check({"pred": "in_hand", "object": "drink_1"}, "RT", [
            ({"RT__holding": "drink_1"}, True), ({"RT__holding": "label_17"}, False), ({}, False)])
        self.check({"pred": "hand_empty"}, "RT", [({}, True), ({"RT__holding": "drink_1"}, False)])
        self.check({"pred": "at", "object": "box_31", "place": "cage_1.slot_3", "negate": True}, "LG", [
            ({"box_31__place": "LG.hand"}, True), ({"box_31__place": "cage_1.slot_3"}, False),
            ({}, True)])  # an unreported place is not that place

    def test_state_and_stability(self):
        self.check({"pred": "state_is", "target": "label_17", "state": "adhered"}, "RT", [
            ({"label_17__state": "adhered"}, True), ({"label_17__state": "lifted"}, False), ({}, False)])
        self.check({"pred": "stable", "object": "box_33", "seconds": 2}, "LG", [
            ({"box_33__moving": False}, True), ({"box_33__moving": True}, False),
            ({}, False)])  # unknown motion is not stable

    def test_ranges_include_their_bounds_and_reject_non_numbers(self):
        within = {"pred": "measure_in_range", "quantity": "torque_nm", "target": "S4", "min": 1.08, "max": 1.32}
        self.check(within, "MF", [({"S4__torque_nm": v}, e) for v, e in
                                  ((1.08, True), (1.32, True), (1.0799, False), (1.3201, False), (None, False),
                                   (True, False), ("1.2", False))])
        below_min = {"pred": "measure_in_range", "quantity": "torque_nm", "target": "S4", "max": 1.08}
        self.check(below_min, "MF", [({"S4__torque_nm": 0.0}, True), ({"S4__torque_nm": 1.08}, True),
                                     ({"S4__torque_nm": 1.081}, False)])
        exact = {"pred": "measure_in_range", "quantity": "plate_count", "target": "p", "min": 6, "max": 6}
        self.check(exact, "HT", [({"p__plate_count": 6}, True), ({"p__plate_count": 5}, False)])

    def test_pose_tolerance_is_inclusive_on_both_errors(self):
        pose = {"pred": "pose_within", "object": "b", "target": "s", "tol_mm": 10, "tol_deg": 3}
        self.check(pose, "LG", [
            ({"b__place": "s", "b__pose_error_mm": 10, "b__pose_error_deg": 3}, True),
            ({"b__place": "s", "b__pose_error_mm": 10.001, "b__pose_error_deg": 0}, False),
            ({"b__place": "s", "b__pose_error_mm": 0, "b__pose_error_deg": 3.001}, False),
            ({"b__place": "s", "b__pose_error_mm": None, "b__pose_error_deg": 0}, False),
            ({"b__place": "t", "b__pose_error_mm": 0, "b__pose_error_deg": 0}, False)])


class BindingTest(unittest.TestCase):
    def test_mf2_unrolls_four_fastening_steps_between_pick_and_place(self):
        expected = [(1, "pick", {"object": "driver_1", "source": "tool_stand_1"})]
        expected += [(i, "fasten.torque", {"tool": "driver_1", "screw": f"bracket_1.S{i - 1}", **TORQUE}) for i in range(2, 6)]
        expected += [(6, "place", {"object": "driver_1", "target": "tool_stand_1"})]
        steps = expand_steps(CATALOG.task("MF-2"))
        self.assertEqual(expected, [(s.index, s.skill, s.args) for s in steps])
        self.assertIsInstance(steps[1].args["torque_nm"], float)  # a whole placeholder keeps its type

    def test_rt2_unrolls_one_alignment_per_row_with_an_integer_tolerance(self):
        steps = expand_steps(CATALOG.task("RT-2"))
        self.assertEqual([(i, "align.facing", {"row": f"shelf_A.row_{i}", "tol_mm": 5}) for i in (1, 2, 3)],
                         [(s.index, s.skill, s.args) for s in steps])
        self.assertIs(int, type(steps[0].args["tol_mm"]))

    def test_a_skills_conditions_bind_to_the_step_arguments(self):
        skill = CATALOG.skills["fasten.torque"]
        args = {"tool": "driver_1", "screw": "bracket_1.S4", **TORQUE}
        self.assertEqual([
            {"pred": "in_hand", "object": "driver_1"},
            {"pred": "measure_in_range", "quantity": "torque_nm", "target": "bracket_1.S4", "max": 1.08,
             "source": "tool_controller"},
        ], expand_predicates(skill.pre, args))
        self.assertEqual([
            {"pred": "measure_in_range", "quantity": "torque_nm", "target": "bracket_1.S4", "min": 1.08, "max": 1.32,
             "source": "tool_controller"},
            {"pred": "state_is", "target": "bracket_1.S4", "state": "seated"},
        ], expand_predicates(skill.post, args))

    def test_a_task_success_condition_unrolls_its_foreach(self):
        task = CATALOG.task("MF-2")
        screws = [f"bracket_1.S{i}" for i in (1, 2, 3, 4)]
        expected = [{"pred": "measure_in_range", "quantity": "torque_nm", "target": s, "min": 1.08, "max": 1.32,
                     "source": "tool_controller"} for s in screws]
        expected += [{"pred": "state_is", "target": s, "state": "seated"} for s in screws] + [{"pred": "hand_empty"}]
        self.assertEqual(expected, expand_predicates(task.success, task.params))
        plates = expand_predicates(CATALOG.task("HT-1").success, CATALOG.task("HT-1").params)[1]
        self.assertEqual((6, 6), (plates["min"], plates["max"]))
        self.assertEqual("브래킷 나사 bracket_1.S1, bracket_1.S2, bracket_1.S3, bracket_1.S4를 전동 드라이버로 1.2 N·m까지 "
                         "조이고 드라이버를 tool_stand_1에 돌려놓아라", render_instruction(task))


class ConditionTextTest(unittest.TestCase):
    """The audit finds a logged check's condition by its text, so the text must name one condition."""

    def test_reference_texts(self):
        for pred, text in (
            ({"pred": "at", "object": "drink_1", "place": "basket_1"}, "at(drink_1, basket_1)"),
            ({"pred": "at", "object": "drink_1", "place": "fridge_1.shelf_2", "negate": True}, "not at(drink_1, fridge_1.shelf_2)"),
            ({"pred": "pose_within", "object": "box_33", "target": "pallet_1.L1.S2", "tol_mm": 10, "tol_deg": 3},
             "pose(box_33) within 10 mm / 3° of pallet_1.L1.S2"),
            ({"pred": "measure_in_range", "quantity": "torque_nm", "target": "S4", "max": 1.08, "source": "tool_controller"},
             "torque_nm(S4) ≤ 1.08 [tool_controller]"),
            ({"pred": "measure_in_range", "quantity": "plate_count", "target": "p", "min": 6, "max": 6}, "plate_count(p) = 6"),
        ):
            self.assertEqual(text, predicate_text(pred))

    def test_no_two_conditions_in_the_catalog_share_a_text(self):
        seen = {}
        for task in CATALOG.tasks:
            preds = expand_predicates(task.success, task.params)
            for step in expand_steps(task):
                skill = CATALOG.skills[step.skill]
                preds += expand_predicates(skill.pre, step.args) + expand_predicates(skill.post, step.args)
            for pred in preds:
                self.assertEqual(seen.setdefault(predicate_text(pred), pred), pred, task.id)
        self.assertGreater(len(seen), 80)


if __name__ == "__main__":
    unittest.main()
