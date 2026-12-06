"""Read t back from rendered frames (docs/stage-8.md, 확인 3).

    C:\\isaacsim\\python.bat tools\\frames_check.py captures\\s5_concurrent_18.5-23.5 runs\\s5_concurrent
    C:\\isaacsim\\python.bat tools\\frames_check.py captures\\dexbench_18.5-23.5 runs\\s5_concurrent --dexbench

Movie Capture numbers frames by view time code (<name>.NNNN.png, from tools/isaac_render.py or the
Movie Capture window at 30 fps), so frame n was rendered at t = n / 30 s and its clock must show
floor(10 t) / 10. Each clock segment is projected through /World/Camera into the image and counted
as lit when that pixel is bright. With the run folder, each robot's link lamp is also compared with
the real link in truth.jsonl. Needs numpy and Pillow (Isaac Sim's Python has both).
"""

import math
import re
import sys
from pathlib import Path

import numpy as np
from PIL import Image

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from fleet.replay.dexbench import load_dexbench, replay_layout  # noqa: E402
from fleet.replay.usd import APERTURE, DIGITS, SEGMENTS, VIEW_TCPS, clock_text, load_layout, look_at, segment_centre  # noqa: E402

DECODE = {frozenset(lit): char for char, lit in DIGITS.items()}
NUMBERED = re.compile(r"\.(\d+)\.png$")


def frame_number(path):
    return int(NUMBERED.search(path.name).group(1))


def chosen_layout(dexbench):
    """The layout the frames were drawn with: layout.toml, or the four DexBench rooms (dexbench.toml)."""
    return replay_layout(load_dexbench()) if dexbench else load_layout()


def projector(camera, width, height):
    """Stage point -> pixel through /World/Camera: at + rotateXYZ (tilt about X, then turn about Z), or eye + target."""
    if "eye" in camera:
        at = tuple(float(v) for v in camera["eye"])
        rotate = look_at(at, tuple(float(v) for v in camera["target"]))
    else:
        at, rotate = tuple(float(v) for v in camera["at"]), camera["rotate"]
    cx, cy, cz = at
    rx, ry, rz = (math.radians(float(v)) for v in rotate)
    if ry:
        raise SystemExit("frames_check handles a camera turned about X and Z only")
    x_axis = (math.cos(rz), math.sin(rz), 0.0)
    y_axis = (-math.sin(rz) * math.cos(rx), math.cos(rz) * math.cos(rx), math.sin(rx))
    z_axis = (math.sin(rz) * math.sin(rx), -math.cos(rz) * math.sin(rx), math.cos(rx))  # the camera looks down -z
    focal = float(camera["focal"])

    def project(p):
        d = (p[0] - cx, p[1] - cy, p[2] - cz)
        along = lambda axis: d[0] * axis[0] + d[1] * axis[1] + d[2] * axis[2]  # noqa: E731
        depth = -along(z_axis)
        u, v = focal * along(x_axis) / depth, focal * along(y_axis) / depth
        return round((u / APERTURE[0] + 0.5) * width), round((0.5 - v / APERTURE[1]) * height)

    return project


def read_clock(image, spots):
    text = ""
    for k in range(4):
        lit = set()
        for segment in SEGMENTS:
            x, y = spots[(k, segment)]
            patch = image[y - 1:y + 2, x - 1:x + 2, :3].astype(float) / 255
            if patch.mean(axis=(0, 1)) @ (0.2126, 0.7152, 0.0722) > 0.45:
                lit.add(segment)
        text += DECODE.get(frozenset(lit), "?")
    return text


def lamps(run_dir, project, layout):
    """robot -> (pixel of its link lamp, function tick -> link up), from truth.jsonl."""
    import json

    from fleet.audit.hidden import Links
    from fleet.replay.usd import Replay

    truth = [json.loads(line) for line in (Path(run_dir) / "truth.jsonl").read_text(encoding="utf-8").splitlines() if line]
    replay, links = Replay(truth, layout), Links(truth)
    return {robot: (project(replay.lamp(robot)), lambda t, r=robot: links.up("robot", r, t)) for robot in replay.robots}


def ranges(numbers):
    """[3, 4, 5, 9] -> [(3, 5), (9, 9)]"""
    out = []
    for n in numbers:
        if out and n == out[-1][1] + 1:
            out[-1] = (out[-1][0], n)
        else:
            out.append((n, n))
    return out


def main(folder, run_dir=None, dexbench=False):
    folder = Path(folder)
    frames = sorted((p for p in folder.rglob("*.png") if NUMBERED.search(p.name)), key=frame_number)
    if not frames:
        print(f"no <name>.NNNN.png under {folder}")
        return 1
    layout = chosen_layout(dexbench)
    width, height = Image.open(frames[0]).size
    project = projector(layout["camera"], width, height)
    spots = {(k, s): project(segment_centre(layout["clock"], k, s)) for k in range(4) for s in SEGMENTS}
    numbers = [frame_number(p) for p in frames]
    problems = []
    if numbers != list(range(numbers[0], numbers[0] + len(numbers))):
        problems.append(f"frame numbers are not contiguous: {numbers[0]}..{numbers[-1]}, {len(numbers)} files")
    previous, lamp_checks, red_frames = None, 0, {}
    watched = lamps(run_dir, project, layout) if run_dir else {}
    for number, path in zip(numbers, frames):
        image = np.asarray(Image.open(path))
        tick = math.floor(number * 10 / VIEW_TCPS + 1e-9)
        want = clock_text(tick)
        got = read_clock(image, spots)
        if got != want:
            problems.append(f"frame {number} (t = {number / VIEW_TCPS:.3f} s): clock reads {got!r}, expected {want!r}")
        for robot, ((x, y), link_up) in watched.items():
            r, g = image[y - 1:y + 2, x - 1:x + 2, :2].astype(float).mean(axis=(0, 1))
            lamp_checks += 1
            if r > g:
                red_frames.setdefault(robot, []).append(number)
            if (g > r) != link_up(tick):
                problems.append(f"frame {number} (t = {number / VIEW_TCPS:.3f} s): {robot} lamp {'green' if g > r else 'red'},"
                                f" real link {'up' if link_up(tick) else 'down'}")
        if previous is not None and np.array_equal(previous, image):
            problems.append(f"frame {number} is the same image as the frame before it")
        previous = image
    print(f"{len(frames)} frames {numbers[0]}..{numbers[-1]} = t {numbers[0] / VIEW_TCPS:.3f} to {numbers[-1] / VIEW_TCPS:.3f} s,"
          f" {width}x{height}; clock spots {min(spots.values())}..{max(spots.values())}")
    if watched:
        reds = ", ".join(f"{robot} {frames_[0]}..{frames_[-1]}" for robot, frames_ in red_frames.items()) or "none"
        print(f"link lamps: {lamp_checks} checks against truth.jsonl; red frames: {reds}")
    for problem in problems[:15]:
        print("PROBLEM", problem)
    bad = sorted({int(p.split()[1]) for p in problems if p.startswith("frame ") and p.split()[1].isdigit()})
    if bad:
        print("problem frames:", ", ".join(f"{a}..{b}" if a != b else f"{a}" for a, b in ranges(bad)))
    print("OK: every frame shows its own t" + (" and the real link state" if watched else "") if not problems
          else f"{len(problems)} problem(s)")
    return 0 if not problems else 1


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("folder", help="the capture folder (frames <name>.NNNN.png anywhere under it)")
    parser.add_argument("run", nargs="?", default=None, help="the run folder: also compare each link lamp with truth.jsonl")
    parser.add_argument("--dexbench", action="store_true", help="frames of the four DexBench rooms (fleet/replay/dexbench.toml)")
    options = parser.parse_args()
    sys.exit(main(options.folder, options.run, options.dexbench))
