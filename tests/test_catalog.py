"""The shipped catalog meets the assignment's task rules, and the validator
rejects catalogs that break them.

R2: at least three tasks per domain, one of them the DexBench World task
R3: Action compositions differ within a domain; at least ten Actions overall
R4: instruction, skill sequence and success condition; every step names an Action
"""

import dataclasses
import unittest

from fleet.catalog import Step, expand_predicates, expand_steps, load_catalog, render_instruction, validate


def rules(catalog, **limits):
    return {issue.rule for issue in validate(catalog, **limits)}


def with_task(catalog, task_id, **changes):
    tasks = tuple(dataclasses.replace(t, **changes) if t.id == task_id else t for t in catalog.tasks)
    return dataclasses.replace(catalog, tasks=tasks)


def with_skill(catalog, name, **changes):
    skills = dict(catalog.skills)
    skills[name] = dataclasses.replace(skills[name], **changes)
    return dataclasses.replace(catalog, skills=skills)


class ShippedCatalogTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = load_catalog()

    def test_has_no_issues(self):
        self.assertEqual([], [str(issue) for issue in validate(self.catalog)])

    def test_r2_each_domain_runs_its_world_task_and_at_least_three_tasks(self):
        self.assertEqual({"retail", "logistics", "manufacturing", "hotel"}, set(self.catalog.worlds))
        for domain, world in self.catalog.worlds.items():
            tasks = self.catalog.tasks_in(domain)
            self.assertGreaterEqual(len(tasks), 3, domain)
            self.assertEqual([world], [task.name for task in tasks if task.world], domain)

    def test_r3_compositions_differ_within_each_domain(self):
        for domain in self.catalog.worlds:
            compositions = [self.catalog.action_set(task) for task in self.catalog.tasks_in(domain)]
            self.assertEqual(len(compositions), len(set(compositions)), domain)

    def test_r3_at_least_ten_actions_overall(self):
        self.assertGreaterEqual(len(self.catalog.actions_used()), 10)

    def test_r4_every_step_names_a_dexbench_action(self):
        for task in self.catalog.tasks:
            self.assertTrue(task.instruction and task.steps and task.success, task.id)
            for step in task.steps:
                self.assertIn(self.catalog.skills[step.skill].action, self.catalog.actions, f"{task.id} {step.skill}")

    def test_foreach_expands_into_one_step_per_item(self):
        plan = expand_steps(self.catalog.task("MF-2"))
        self.assertEqual(["pick"] + ["fasten.torque"] * 4 + ["place"], [step.skill for step in plan])
        self.assertEqual([1, 2, 3, 4, 5, 6], [step.index for step in plan])
        last_screw = plan[4]
        self.assertEqual("bracket_1.S4", last_screw.args["screw"])
        self.assertEqual(1.08, last_screw.args["torque_min"])  # a whole-value placeholder keeps its type

    def test_skill_predicates_bind_to_step_arguments(self):
        last_screw = expand_steps(self.catalog.task("MF-2"))[4]
        post = expand_predicates(self.catalog.skills[last_screw.skill].post, last_screw.args)
        self.assertEqual("bracket_1.S4", post[0]["target"])
        self.assertEqual((1.08, 1.32), (post[0]["min"], post[0]["max"]))

    def test_success_foreach_checks_every_screw(self):
        task = self.catalog.task("MF-2")
        targets = [p["target"] for p in expand_predicates(task.success, task.params) if p["pred"] == "state_is"]
        self.assertEqual(task.params["screws"], targets)

    def test_instruction_renders_parameters(self):
        text = render_instruction(self.catalog.task("MF-2"))
        self.assertIn("bracket_1.S1, bracket_1.S2", text)
        self.assertNotIn("{", text)


class ValidatorRejectsViolationsTest(unittest.TestCase):
    def setUp(self):
        self.catalog = load_catalog()

    def test_r2_domain_without_its_world_task(self):
        self.assertIn("R2", rules(with_task(self.catalog, "RT-1", world=False)))

    def test_r2_world_task_with_the_wrong_name(self):
        self.assertIn("R2", rules(with_task(self.catalog, "RT-1", name="Drink from a shelf")))

    def test_r2_domain_with_fewer_than_three_tasks(self):
        tasks = tuple(task for task in self.catalog.tasks if task.id != "HT-3")
        self.assertIn("R2", rules(dataclasses.replace(self.catalog, tasks=tasks)))

    def test_r3_two_tasks_in_a_domain_with_the_same_actions(self):
        rt1 = self.catalog.task("RT-1")
        copy = with_task(
            self.catalog, "RT-3",
            instruction=rt1.instruction, params=rt1.params, steps=rt1.steps, success=rt1.success,
        )
        self.assertEqual({"R3"}, rules(copy))  # a valid task in every other respect

    def test_r3_too_few_actions_overall(self):
        self.assertIn("R3", rules(self.catalog, min_actions=len(self.catalog.actions_used()) + 1))

    def test_r4_unknown_skill(self):
        task = self.catalog.task("LG-2")
        steps = (Step(skill="pick.magic", args=task.steps[0].args),) + task.steps[1:]
        self.assertIn("R4", rules(with_task(self.catalog, "LG-2", steps=steps)))

    def test_r4_utility_skill_used_as_a_task_step(self):
        task = self.catalog.task("LG-2")
        steps = task.steps + (Step(skill="retract_to_view", args={}),)
        self.assertIn("R4", rules(with_task(self.catalog, "LG-2", steps=steps)))

    def test_r4_missing_skill_argument(self):
        task = self.catalog.task("LG-2")
        args = {key: value for key, value in task.steps[0].args.items() if key != "source"}
        steps = (dataclasses.replace(task.steps[0], args=args),) + task.steps[1:]
        self.assertIn("R4", rules(with_task(self.catalog, "LG-2", steps=steps)))

    def test_r4_undefined_parameter(self):
        task = self.catalog.task("LG-2")
        args = {**task.steps[0].args, "object": "{no_such_param}"}
        steps = (dataclasses.replace(task.steps[0], args=args),) + task.steps[1:]
        self.assertIn("R4", rules(with_task(self.catalog, "LG-2", steps=steps)))

    def test_r4_empty_instruction(self):
        self.assertIn("R4", rules(with_task(self.catalog, "HT-2", instruction=" ")))

    def test_r4_no_success_condition(self):
        self.assertIn("R4", rules(with_task(self.catalog, "HT-2", success=())))

    def test_schema_unknown_predicate(self):
        success = ({"pred": "teleported", "object": "towel_3"},)
        self.assertIn("schema", rules(with_task(self.catalog, "HT-2", success=success)))

    def test_schema_non_numeric_tolerance(self):
        params = {**self.catalog.task("LG-3").params, "tol_mm": "ten"}
        self.assertIn("schema", rules(with_task(self.catalog, "LG-3", params=params)))

    def test_schema_unknown_rerun_policy(self):
        self.assertIn("schema", rules(with_skill(self.catalog, "wipe", rerun="MAYBE")))

    def test_schema_each_retry_needs_its_own_variant(self):
        self.assertIn("schema", rules(with_skill(self.catalog, "pick", retry_variants=("alt_grasp",))))
        self.assertIn("schema", rules(with_skill(self.catalog, "pick", retry_variants=("alt_grasp", "alt_grasp"))))

    def test_schema_skill_predicate_outside_its_params(self):
        post = ({"pred": "in_hand", "object": "{gripper}"},)
        self.assertIn("schema", rules(with_skill(self.catalog, "wipe", post=post)))


if __name__ == "__main__":
    unittest.main()
