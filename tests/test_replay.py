"""The USD replay (docs/stage-8.md): 1 time code = 1 tick = 0.1 s, the view rescales to 30 per second,
and the scene follows the executor's record. Isaac Sim's own USD checks the same files in
tools/usd_check.py; these tests need only the standard library."""

import re
import unittest

from fleet.audit.hidden import Links
from fleet.replay.usd import (DATA_TCPS, VIEW_TCPS, Replay, clock_lit, clock_text, data_layer, view_layer,
                              write_replay)
from tests.scenario_runs import ALL, result, truth


def samples(text, prim, attribute):
    """{time code: value} of one attribute's time samples in USDA text."""
    block = text[text.index(f'def Cube "{prim}"') if f'def Cube "{prim}"' in text else text.index(f'"{prim}"'):]
    body = block[block.index(f"{attribute}.timeSamples = {{") + len(attribute) + 16:]
    body = body[:body.index("}")]
    return {float(k): v.strip().rstrip(",") for k, v in re.findall(r"([\d.]+): ([^\n]+)", body)}


class ClockTest(unittest.TestCase):
    def test_the_clock_shows_tenths_of_a_second(self):
        self.assertEqual(("  00", " 235", " 866", "1000"), tuple(clock_text(t) for t in (0, 235, 866, 1000)))
        lit = clock_lit(235)  # " 23.5": tens 2, ones 3, tenths 5
        self.assertEqual({"a", "b", "g", "e", "d"}, {s for (k, s), on in lit.items() if k == 1 and on})
        self.assertEqual(set(), {s for (k, s), on in lit.items() if k == 0 and on})

    def test_the_data_layer_keys_every_change_by_tick_and_the_view_rescales(self):
        replay = Replay(truth("s5_concurrent"))
        text = data_layer(replay, "s5_concurrent")
        self.assertIn(f"timeCodesPerSecond = {DATA_TCPS}", text)
        self.assertIn(f"endTimeCode = {replay.end}", text)
        tenths_top = samples(text, "D3a", "visibility")  # segment a of the tenths digit: off only for 1, 4, 7
        self.assertTrue(all(k == int(k) for k in tenths_top))
        self.assertEqual('"invisible"', tenths_top[1.0])  # t = 0.1 s shows 1
        self.assertEqual('"inherited"', tenths_top[2.0])  # t = 0.2 s shows 2
        view = view_layer("replay.usda", 18.5, 23.5)
        self.assertIn(f"timeCodesPerSecond = {VIEW_TCPS}", view)
        self.assertIn("startTimeCode = 555", view)
        self.assertIn("endTimeCode = 705", view)
        self.assertIn("subLayers = [@./replay.usda@]", view)


class SceneTest(unittest.TestCase):
    def test_the_hand_reaches_the_target_during_the_work_phase(self):
        replay = Replay(truth("s5_concurrent"))
        received = next(r for r in truth("s5_concurrent") if r["kind"] == "CMD_RECEIVED" and r["args"].get("screw") == "bracket_1.S4")
        work = next(round(r["t"] * 10) for r in truth("s5_concurrent") if r["kind"] == "PHASE" and r["cmd_id"] == received["cmd_id"])
        self.assertEqual(replay.point("MF", "bracket_1.S4"), replay.hand["MF"].at(work))
        self.assertEqual(replay.point("MF", "@home"), replay.hand["MF"].at(0))

    def test_objects_end_where_the_hidden_world_ends(self):
        for name in ("s1_normal", "s5_concurrent", "x7_operator_contention"):
            replay = Replay(truth(name))
            final = truth(name)[-1]["world"]
            for subject, robot in replay.objects().items():
                place = final[subject]["place"]
                end = replay.object_path(subject, robot).at(replay.end)
                if not place.endswith(".hand"):
                    expected = replay.point(robot, place)
                    self.assertEqual(expected[:2], end[:2], (name, subject, place))

    def test_the_link_lamp_follows_the_real_cuts(self):
        replay = Replay(truth("s4c_fasten_done"))
        [(down, up)] = Links(truth("s4c_fasten_done")).down_spans("robot", "MF")
        self.assertEqual([(0, True), (down, False), (up, True)], replay.link_changes("MF"))
        self.assertEqual([(0, True)], replay.link_changes("RT"))

    def test_every_scenario_can_be_drawn_and_drawing_is_deterministic(self):
        for name in ALL:
            data, view, replay = write_replay(result(name).out_dir)
            text = data.read_text(encoding="utf-8")
            self.assertEqual(text.count("{"), text.count("}"), name)
            self.assertEqual(text, data_layer(Replay(truth(name)), result(name).out_dir.name), name)
            self.assertTrue(view.name.startswith("replay_view_0.0-"), name)
            for robot in ("RT", "LG", "MF", "HT"):
                self.assertIn(f'def Xform "{robot}"', text, name)


if __name__ == "__main__":
    unittest.main()
