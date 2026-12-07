"""The replay inside DexBench's four rooms (docs/stage-8.md, docs/decisions.md D-59).

    python -m fleet usd runs/s5_concurrent --start 18.5 --end 23.5 --dexbench C:\\Users\\<you>\\work\\dexbench\\assets

writes, in runs/<run>/dexbench/:
    replay.usda       the data layer that fleet.replay.usd draws, with each robot's cell in its own room: the robot
                      where it stands there, its anchors on the room's fixtures (fleet/replay/dexbench.toml)
    rooms.usda        the four rooms, referenced from the DexBench assets folder (absolute paths, nothing copied),
                      on a 2 x 2 grid, with their walls, ceilings and wall dressing hidden (like DexBench's own E2)
    replay_view_<start>-<end>.usda   the stage to open in Isaac Sim: both layers, 30 time codes per second,
                      looking through /World/Camera (all four rooms); /World/CloseMF and /World/CloseHT are close-ups
The rooms are scenery: the replay still draws only the executor's record (D-56). The assets come from the public
Hugging Face dataset RLWRLD/DexBench-assets (tools/dexbench_assets.py downloads them).
"""

from __future__ import annotations

import json
import tomllib
from pathlib import Path
from typing import Any

from fleet.protocol import seconds

from .usd import Replay, ReplayError, add, data_layer, load_layout, num, vec, view_layer

DEXBENCH = Path(__file__).with_name("dexbench.toml")
TOOLS = "tools/dexbench_assets.py"


def load_dexbench(path: Path = DEXBENCH) -> dict[str, Any]:
    with Path(path).open("rb") as handle:
        return tomllib.load(handle)


def placements(dex: dict[str, Any]) -> dict[str, tuple[float, float, float]]:
    """Each room's south-west floor corner on the stage: rooms in reading order, `columns` to a row, the first row
    the far one, each centred in its column and row, the whole grid centred on the stage origin."""
    robots, columns, gap = list(dex["rooms"]), int(dex.get("columns", 2)), float(dex.get("gap", 1.0))
    rows = -(-len(robots) // columns)
    size = {robot: tuple(float(v) for v in dex["rooms"][robot]["size"]) for robot in robots}
    widths = [max(size[r][0] for i, r in enumerate(robots) if i % columns == c) for c in range(columns)]
    depths = [max(size[r][1] for i, r in enumerate(robots) if i // columns == row) for row in range(rows)]
    x0 = -(sum(widths) + gap * (columns - 1)) / 2
    starts_x = [x0 + sum(widths[:c]) + gap * c for c in range(columns)]
    starts_y, y = {}, -(sum(depths) + gap * (rows - 1)) / 2
    for row in reversed(range(rows)):  # the near row has the smallest y
        starts_y[row] = y
        y += depths[row] + gap
    return {robot: (round(starts_x[i % columns] + (widths[i % columns] - size[robot][0]) / 2, 4),
                    round(starts_y[i // columns] + (depths[i // columns] - size[robot][1]) / 2, 4), 0.0)
            for i, robot in enumerate(robots)}


def replay_layout(dex: dict[str, Any], base: dict[str, Any] | None = None) -> dict[str, Any]:
    """The Replay layout: layout.toml's robot points, reach and objects, with every cell placed in its room."""
    base = base or load_layout()
    origin = placements(dex)
    model = dex.get("robot_model", {})
    layout = {key: base[key] for key in ("home", "front", "shoulder", "reach") if key in base}
    layout.update({key: model[key] for key in ("home", "front", "shoulder") if key in model})  # the model's hand and shoulder
    layout["objects"] = {**base.get("objects", {}), **dex.get("objects", {})}  # a colour that stands out in its room
    layout.update(columns=int(dex.get("columns", 2)), lamp_radius=float(dex.get("lamp_radius", 0.09)),
                  lights=dex.get("lights", {}), camera=dex["camera"], clock=dex["clock"], cells={}, cameras={}, clocks={})
    for robot, room in dex["rooms"].items():
        o = origin[robot]
        layout["cells"][robot] = {"origin": list(o), "robot": room["robot"], "anchors": room["anchors"],
                                  "lamp": room["lamp"], "floor": False, "stands": False}
        if model:
            layout["cells"][robot].update(body=False, head_z=float(model.get("head_z", 1.3)))
        if "close" in room:
            close = room["close"]
            layout["cameras"][f"Close{robot}"] = {**close, "eye": list(add(o, tuple(close["eye"]))),
                                                  "target": list(add(o, tuple(close["target"])))}
        if "clock" in room:
            layout["clocks"][f"Clock{robot}"] = {**room["clock"], "at": list(add(o, tuple(room["clock"]["at"])))}
    return layout


def nested_overs(entries: dict[str, list[str]], depth: int) -> list[str]:
    """`over` blocks for prim paths relative to the current prim ("A/B/C"), each with its lines of opinions."""
    tree: dict[str, Any] = {}
    for path, body in entries.items():
        node = tree
        for part in path.split("/"):
            node = node.setdefault(part, {})
        node.setdefault("", []).extend(body)
    lines: list[str] = []

    def emit(node: dict[str, Any], level: int) -> None:
        pad = "    " * level
        for name in sorted(k for k in node if k):
            lines.extend([f'{pad}over "{name}"', pad + "{"])
            lines.extend(pad + "    " + text for text in node[name].get("", []))
            emit(node[name], level + 1)
            lines.append(pad + "}")

    emit(tree, depth)
    return lines


def rooms_layer(dex: dict[str, Any], assets: Path) -> str:
    """rooms.usda: the rooms on the grid, their fixtures, what is hidden and what physics is switched off."""
    origin, model = placements(dex), dex.get("robot_model", {})
    lines = ["#usda 1.0", "(", f'    doc = "DexBench rooms for the replay: RLWRLD/DexBench-assets@{dex["assets_revision"][:12]},'
             f' referenced from {assets.as_posix()} (fleet/replay/dexbench.py)"', '    defaultPrim = "World"',
             "    metersPerUnit = 1", '    upAxis = "Z"', ")", "", 'over "World"', "{"]
    for robot, room in dex["rooms"].items():
        scene = assets / room["scene"]
        if not scene.is_file():
            raise ReplayError(f"{scene} is missing: download the DexBench assets first ({TOOLS})")
        lines += [f'    def Xform "Room{robot}" (', f'        doc = "{room["title"]}"', f"        prepend references = @{scene.as_posix()}@",
                  "    )", "    {", f"        double3 xformOp:translate = {vec(origin[robot])}",
                  '        uniform token[] xformOpOrder = ["xformOp:translate"]']
        entries = {path: ['token visibility = "invisible"'] for path in room.get("hide", [])}
        for path in room.get("still", []):
            entries.setdefault(path, []).append("bool physics:rigidBodyEnabled = false")
        for path in room.get("joints_off", []):  # a joint between two bodies that no longer move is a PhysX error
            entries.setdefault(path, []).append("bool physics:jointEnabled = false")
        lines += nested_overs(entries, 2)
        for fixture in room.get("fixtures", []):
            asset = assets / fixture["asset"]
            if not asset.is_file():
                raise ReplayError(f"{asset} is missing: download it with {TOOLS} --package {Path(fixture['asset']).parts[1]}")
            ops = ['"xformOp:translate"'] + (['"xformOp:rotateXYZ"'] if fixture.get("yaw") else []) + (['"xformOp:scale"'] if "scale" in fixture else [])
            lines += [f'        def Xform "{fixture["name"]}" (', f"            prepend references = @{asset.as_posix()}@",
                      '            variants = {', '                string Newton = "Disabled"', "            }", "        )", "        {",
                      f"            double3 xformOp:translate = {vec(tuple(float(v) for v in fixture['at']))}"]
            if fixture.get("yaw"):
                lines.append(f"            float3 xformOp:rotateXYZ = (0, 0, {num(float(fixture['yaw']))})")
            if "scale" in fixture:
                lines.append(f"            float3 xformOp:scale = {vec(tuple(float(v) for v in fixture['scale']))}")
            lines += [f"            uniform token[] xformOpOrder = [{', '.join(ops)}]", "        }"]
        if model:
            lines += robot_model(model, room, assets)
        lines.append("    }")
    return "\n".join(lines + ["}", ""])


def robot_model(model: dict[str, Any], room: dict[str, Any], assets: Path) -> list[str]:
    """DexBench's robot where the room's robot stands, in its default pose: joints, articulation and camera
    switched off and every rigid body made static, so it only shows the robot's shape (D-61)."""
    asset = assets / model["asset"]
    if not asset.is_file():
        raise ReplayError(f'{asset} is missing: download it with {TOOLS} --include "{Path(model["asset"]).parent.parent.as_posix()}/**"')
    x, y = (float(v) for v in room["robot"]["at"])
    yaw = float(room["robot"].get("yaw", 0.0)) + float(model.get("forward_yaw", 0.0))
    lines = ['        def Xform "DexBenchRobot" (', f"            prepend references = @{asset.as_posix()}@", "        )", "        {",
             f"            double3 xformOp:translate = {vec((x, y, 0.0))}", f"            float3 xformOp:rotateXYZ = (0, 0, {num(yaw)})",
             '            uniform token[] xformOpOrder = ["xformOp:translate", "xformOp:rotateXYZ"]']
    for name in model.get("off", []):
        lines += [f'            over "{name}" (', "                active = false", "            )", "            {", "            }"]
    for name in model.get("bodies", []):
        lines += [f'            over "{name}"', "            {", "                bool physics:rigidBodyEnabled = false", "            }"]
    return lines + ["        }"]


def write_dexbench(run_dir: Path | str, start: float | None, end: float | None, assets: Path | str,
                   dex: dict[str, Any] | None = None) -> tuple[Path, Path, Path, Replay]:
    """Write runs/<run>/dexbench/{replay.usda, rooms.usda, replay_view_<start>-<end>.usda}."""
    run_dir, assets, dex = Path(run_dir), Path(assets).resolve(), dex or load_dexbench()
    truth = [json.loads(line) for line in (run_dir / "truth.jsonl").read_text(encoding="utf-8").splitlines() if line]
    replay = Replay(truth, replay_layout(dex))
    start = 0.0 if start is None else start
    end = seconds(replay.end) if end is None else end
    if not 0 <= start < end <= seconds(replay.end):
        raise ReplayError(f"window must lie in 0.0 to {seconds(replay.end)} s, got {start} to {end}")
    out = run_dir / "dexbench"
    out.mkdir(exist_ok=True)
    rooms = out / "rooms.usda"
    rooms.write_text(rooms_layer(dex, assets), encoding="utf-8", newline="\n")
    data = out / "replay.usda"
    data.write_text(data_layer(replay, f"{run_dir.name} in DexBench rooms"), encoding="utf-8", newline="\n")
    view = out / f"replay_view_{start:.1f}-{end:.1f}.usda"
    view.write_text(view_layer(data.name, start, end, sublayers=[rooms.name, data.name], camera="/World/Camera"),
                    encoding="utf-8", newline="\n")
    return data, rooms, view, replay
