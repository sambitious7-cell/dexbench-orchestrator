"""Adding a task is adding files (README "새 작업 추가"): no code changes.

The test copies the catalog and adds RT-4 (return a drink from a basket to the fridge shelf:
pick → place, both skills already in the registry). The task goes into a work order of its own and
its object into a scene of its own, so the fifteen recorded scenarios stay as they are. It then runs
through the same `fleet.run.run` as every scenario: planned from the definition, executed, judged
from observations and verified after the run.
"""

import shutil
import tempfile
import unittest
from pathlib import Path

from fleet.catalog import load_catalog, validate
from fleet.run import run

REPO = Path(__file__).resolve().parents[1]

TASK = """\
id = "RT-4"
domain = "retail"
name = "Return a drink to the fridge shelf"
world = false
instruction = "바구니 {basket}의 음료 {item}을(를) 냉장고 선반 {shelf}에 다시 놓아라"
priority = 3
resources = ["fridge_1", "basket_2"]

[params]
item = "drink_2"
basket = "basket_2"
shelf = "fridge_1.shelf_1"

[[steps]]
skill = "pick"
args = { object = "{item}", source = "{basket}" }

[[steps]]
skill = "place"
args = { object = "{item}", target = "{shelf}" }

[success]
all = [
  { pred = "at", object = "{item}", place = "{shelf}" },
  { pred = "hand_empty" },
]
"""

WORK_ORDER = '[queues]\nRT = ["RT-4"]\n'
SCENE = '[cells.RT]\n"drink_2" = { place = "basket_2", state = "intact" }\n'
SCENARIO = """\
name = "n1_rt4"
description = "새 작업 RT-4: 작업 파일, 작업 지시, 장면만 더함"
seed = 1
max_seconds = 60
[inputs]
site = "site.toml"
work_order = "work_order_rt4.toml"
scene = "scene_rt4.toml"
"""


class NewTaskTest(unittest.TestCase):
    def test_a_new_task_runs_from_its_files_alone(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shutil.copytree(REPO / "catalog", root / "catalog")
            (root / "catalog" / "tasks" / "retail" / "RT-4.toml").write_text(TASK, encoding="utf-8")
            scenarios = root / "scenarios"
            scenarios.mkdir()
            shutil.copy(REPO / "scenarios" / "site.toml", scenarios / "site.toml")
            (scenarios / "work_order_rt4.toml").write_text(WORK_ORDER, encoding="utf-8")
            (scenarios / "scene_rt4.toml").write_text(SCENE, encoding="utf-8")
            (scenarios / "n1_rt4.toml").write_text(SCENARIO, encoding="utf-8")

            catalog = load_catalog(root / "catalog")
            self.assertEqual([], validate(catalog))  # RT-4's Actions (Picking, Placing) differ from RT-1..3
            self.assertIn("RT-4", [task.id for task in catalog.tasks])
            result = run(scenarios / "n1_rt4.toml", root / "out", catalog=catalog)
            events = result.orchestrator.log.records

        self.assertTrue(result.finished)
        started = [e["instruction"] for e in events if e["kind"] == "TASK"]
        self.assertEqual(["바구니 basket_2의 음료 drink_2을(를) 냉장고 선반 fridge_1.shelf_1에 다시 놓아라"], started)
        verdicts = [(e["rule"], e.get("skill")) for e in events if e["kind"] == "VERDICT"]
        self.assertEqual([("V1", "pick"), ("V1", "place"), ("T1", None)], verdicts)
        self.assertEqual(["RT-4#1"], [task.run_id for task in result.orchestrator.loops["RT"].done])
        self.assertTrue(result.audit.passed)  # verified after the run against the executor's actual state


if __name__ == "__main__":
    unittest.main()
