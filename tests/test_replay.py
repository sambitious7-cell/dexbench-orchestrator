"""The USD replay (docs/stage-8.md): 1 time code = 1 tick = 0.1 s, the view rescales to 30 per second,
and the scene follows the executor's record. Isaac Sim's own USD checks the same files in
tools/usd_check.py; these tests need only the standard library."""

import re
import unittest

import tempfile
from pathlib import Path

from fleet.audit.hidden import Links
from fleet.replay.dexbench import load_dexbench, placements, replay_layout, rooms_layer, write_dexbench
from fleet.replay.usd import (DATA_TCPS, VIEW_TCPS, Replay, ReplayError, clock_lit, clock_text, data_layer, load_layout,
                              look_at, segment_centre, view_layer, write_replay)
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


class DexBenchRoomsTest(unittest.TestCase):
    """The replay inside DexBench's rooms (fleet/replay/dexbench.toml, D-59). The assets are not needed here:
    the rooms layer only names their files, and tools/usd_check.py checks the composed stage with them."""

    def setUp(self):
        self.dex = load_dexbench()

    def test_every_anchor_of_layout_toml_has_a_place_in_its_room(self):
        plain = load_layout()["cells"]
        self.assertEqual(list(plain), list(self.dex["rooms"]))
        for robot, cell in plain.items():
            self.assertEqual(set(cell["anchors"]), set(self.dex["rooms"][robot]["anchors"]), robot)
            width, depth = self.dex["rooms"][robot]["size"]
            for name, (x, y, z) in self.dex["rooms"][robot]["anchors"].items():
                self.assertTrue(0 <= x <= width and 0 <= y <= depth and 0 < z < 2.5, (robot, name))

    def test_rooms_sit_on_a_grid_without_touching(self):
        origin = placements(self.dex)
        boxes = {r: (o[0], o[1], o[0] + self.dex["rooms"][r]["size"][0], o[1] + self.dex["rooms"][r]["size"][1]) for r, o in origin.items()}
        for a in boxes:
            for b in boxes:
                if a < b:
                    ax0, ay0, ax1, ay1 = boxes[a]
                    bx0, by0, bx1, by1 = boxes[b]
                    self.assertTrue(ax1 <= bx0 or bx1 <= ax0 or ay1 <= by0 or by1 <= ay0, (a, b))
        self.assertGreater(origin["RT"][1], origin["MF"][1])  # the first row is the far one, as in the console
        self.assertLess(origin["RT"][0], origin["LG"][0])

    def test_robots_stand_and_face_where_the_room_says(self):
        replay = Replay(truth("s5_concurrent"), replay_layout(self.dex))
        origin = placements(self.dex)
        for robot, room in self.dex["rooms"].items():
            x, y = room["robot"]["at"]
            stand = replay.on_robot(robot, (0.0, -0.9, 0.0))
            self.assertAlmostEqual(origin[robot][0] + x, stand[0], places=9)
            self.assertAlmostEqual(origin[robot][1] + y, stand[1], places=9)
        ahead = replay.on_robot("LG", (0.0, -0.9 + 1.0, 0.0))  # LG faces -x (yaw 90)
        lg = replay.on_robot("LG", (0.0, -0.9, 0.0))
        self.assertAlmostEqual(-1.0, ahead[0] - lg[0], places=9)
        self.assertAlmostEqual(0.0, ahead[1] - lg[1], places=9)
        received = next(r for r in truth("s5_concurrent") if r["kind"] == "CMD_RECEIVED" and r["args"].get("screw") == "bracket_1.S4")
        work = next(round(r["t"] * 10) for r in truth("s5_concurrent") if r["kind"] == "PHASE" and r["cmd_id"] == received["cmd_id"])
        self.assertEqual(replay.point("MF", "bracket_1.S4"), replay.hand["MF"].at(work))

    def test_every_scenario_can_be_drawn_in_the_rooms(self):
        objects = replay_layout(self.dex)["objects"]  # dexbench.toml recolours some objects, the rest stay as layout.toml has them
        self.assertEqual(self.dex["objects"]["plate_stack_1"], objects["plate_stack_1"])
        self.assertEqual(load_layout()["objects"]["drink_1"], objects["drink_1"])
        for name in ALL:
            text = data_layer(Replay(truth(name), replay_layout(self.dex)), name)
            self.assertEqual(text.count("{"), text.count("}"), name)
            self.assertNotIn('"Floor"', text, name)  # the rooms have floors and fixtures of their own
            for camera in ("Camera", "CloseMF", "CloseHT"):
                self.assertIn(f'def Camera "{camera}"', text, name)

    def fake_assets(self, assets):
        """Empty stand-ins for every file the rooms layer names (it checks they exist, not what they hold)."""
        names = [self.dex["robot_model"]["asset"]]
        for room in self.dex["rooms"].values():
            names += [room["scene"]] + [f["asset"] for f in room.get("fixtures", [])]
        for path in names:
            (assets / path).parent.mkdir(parents=True, exist_ok=True)
            (assets / path).write_text("#usda 1.0\n", encoding="utf-8")

    def test_the_robot_model_stands_in_for_the_body_and_keeps_still(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.fake_assets(Path(tmp))
            text = rooms_layer(self.dex, Path(tmp))
        model = self.dex["robot_model"]
        ht = text[text.index('def Xform "RoomHT"'):]
        robot = ht[ht.index('def Xform "DexBenchRobot"'):]
        self.assertIn("float3 xformOp:rotateXYZ = (0, 0, 0)", robot)  # HT faces +x (yaw -90), the model faces +x
        self.assertIn("double3 xformOp:translate = (1.4, 1.37, 0)", robot)
        self.assertRegex(robot, r'over "joints" \(\s*active = false')  # no joint, no articulation for PhysX to build
        self.assertEqual(4 * len(model["bodies"]), text.count("bool physics:rigidBodyEnabled = false") - 3)  # + 3 LG fixtures
        self.assertEqual(81, len(model["bodies"]))
        data = data_layer(Replay(truth("s5_concurrent"), replay_layout(self.dex)), "s5")
        self.assertNotIn('def Capsule "Body"', data)  # our capsule body and head give way to the model
        self.assertIn('def Sphere "Hand"', data)
        home = Replay(truth("s5_concurrent"), replay_layout(self.dex)).point("HT", "@home")
        self.assertAlmostEqual(0.70, home[2], places=9)  # the hand marker rests in the model's hanging right hand

    def test_the_rooms_layer_references_hides_and_stills(self):
        with tempfile.TemporaryDirectory() as tmp:
            assets = Path(tmp)
            self.fake_assets(assets)
            text = rooms_layer(self.dex, assets)
            self.assertIn(f"@{(assets / self.dex['rooms']['MF']['scene']).as_posix()}@", text)
            mf = text[text.index('def Xform "RoomMF"'):text.index('def Xform "RoomHT"')]
            self.assertRegex(mf, r'over "Geom"\s*\{\s*over "Wall_E"\s*\{\s*token visibility = "invisible"')
            self.assertIn("bool physics:rigidBodyEnabled = false", text[text.index('def Xform "RoomLG"'):])
            self.assertEqual(2, text.count("bool physics:jointEnabled = false"))  # the stilled rollers' joints (a PhysX error otherwise)
            self.assertIn('string Newton = "Disabled"', text[text.index('def Xform "RoomRT"'):text.index('def Xform "RoomLG"')])
            self.assertEqual(text.count("{"), text.count("}"))
            (assets / self.dex["rooms"]["HT"]["scene"]).unlink()
            with self.assertRaises(ReplayError):
                rooms_layer(self.dex, assets)

    def test_the_view_opens_on_the_overview_camera(self):
        with tempfile.TemporaryDirectory() as tmp:
            assets, run = Path(tmp) / "assets", Path(tmp) / "run"
            self.fake_assets(assets)
            run.mkdir()
            (run / "truth.jsonl").write_bytes((result("s5_concurrent").out_dir / "truth.jsonl").read_bytes())
            data, rooms, view, _ = write_dexbench(run, 18.5, 23.5, assets, self.dex)
            text = view.read_text(encoding="utf-8")
            self.assertIn('string boundCamera = "/World/Camera"', text)
            self.assertIn("subLayers = [@./rooms.usda@, @./replay.usda@]", text)
            self.assertEqual(("replay.usda", "rooms.usda", "dexbench"), (data.name, rooms.name, view.parent.name))

    def test_cameras_and_turned_clocks(self):
        self.assertEqual((90.0, 0.0, 0.0), look_at((0, 0, 1), (0, 5, 1)))  # level, along +y
        self.assertEqual(0.0, look_at((0, 0, 5), (0, 0, 0))[0])  # straight down: no tilt from USD's default
        tilt, _, turn = look_at((0, 0, 1), (-3, 0, 1))  # level, along -x
        self.assertEqual((90.0, 90.0), (tilt, turn))
        flat = {"at": [1.0, 2.0, 0.5], "scale": 0.5}
        turned = {**flat, "yaw": 90.0}
        x, y, z = segment_centre(turned, 3, "b")
        fx, fy, fz = segment_centre(flat, 3, "b")
        self.assertAlmostEqual(1.0, x, places=9)  # a quarter turn about the clock's corner
        self.assertAlmostEqual(2.0 + (fx - 1.0), y, places=9)
        self.assertEqual(fz, z)


if __name__ == "__main__":
    unittest.main()
