"""Check a replay with Isaac Sim's own USD (docs/stage-8.md, 확인 1). Kit is not started.

    tools\\isaac_python.ps1 tools\\usd_check.py runs\\s5_concurrent\\replay_view_18.5-23.5.usda
    tools\\isaac_python.ps1 tools\\usd_check.py runs\\s5_concurrent\\dexbench\\replay_view_18.5-23.5.usda

0. Every layer and asset the view references resolves (the DexBench rooms, when the view is of them).

1. The data layer has 10 time codes per second and covers the run; the view has 30.
2. Through the view, the clock shows floor(t * 10) / 10 at every view time code of the window,
   read back from the segments' visibility: 1 data time code = 0.1 s after USD's rescaling.
3. The robot link lamps follow the real link cuts in truth.jsonl, and the hand moves.
"""

import json
import sys
from pathlib import Path

from pxr import Usd, UsdUtils

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from fleet.audit.hidden import NEVER, Links  # noqa: E402  (stdlib only; after the path is set)
from fleet.replay.usd import DATA_TCPS, DIGITS, SEGMENTS, VIEW_TCPS, clock_text  # noqa: E402

DECODE = {frozenset(lit): char for char, lit in DIGITS.items()}


def read_clock(stage, code):
    text = ""
    for k in range(4):
        lit = {s for s in SEGMENTS
               if stage.GetPrimAtPath(f"/World/Clock/D{k}{s}").GetAttribute("visibility").Get(code) != "invisible"}
        text += DECODE.get(frozenset(lit), "?")
    return text


def main(view_path):
    view_path = Path(view_path).resolve()
    view = Usd.Stage.Open(str(view_path))
    data = Usd.Stage.Open(str(view_path.with_name("replay.usda")))
    run_dir = view_path.parent if (view_path.parent / "truth.jsonl").is_file() else view_path.parent.parent  # dexbench/ is inside the run
    truth = [json.loads(line) for line in (run_dir / "truth.jsonl").read_text(encoding="utf-8").splitlines()]
    end = round(truth[-1]["t"] * 10)
    problems = []
    layers, assets, unresolved = UsdUtils.ComputeAllDependencies(str(view_path))
    builtin = [u for u in unresolved if str(u).endswith(".mdl") and "/" not in str(u) and "\\" not in str(u)]
    print(f"layers: {len(layers)}, assets: {len(assets)}, unresolved: {len(unresolved) - len(builtin)}"
          + (f" (and {', '.join(sorted(set(map(str, builtin))))}: Kit's own MDL, found by Kit, not by plain USD)" if builtin else ""))
    problems += [f"unresolved reference {u}" for u in unresolved if u not in builtin]
    if (data.GetTimeCodesPerSecond(), data.GetStartTimeCode(), data.GetEndTimeCode()) != (DATA_TCPS, 0, end):
        problems.append(f"data layer: {data.GetTimeCodesPerSecond()} tcps, {data.GetStartTimeCode()}..{data.GetEndTimeCode()}")
    if view.GetTimeCodesPerSecond() != VIEW_TCPS:
        problems.append(f"view: {view.GetTimeCodesPerSecond()} tcps")
    start, stop = int(view.GetStartTimeCode()), int(view.GetEndTimeCode())
    checked = 0
    for code in range(start, stop + 1):  # every frame Movie Capture would render at 30 fps
        want = clock_text(int(code * DATA_TCPS / VIEW_TCPS + 1e-9))
        got = read_clock(view, code)
        checked += 1
        if got != want:
            problems.append(f"view time code {code} (t = {code / VIEW_TCPS:.3f} s): clock shows {got!r}, expected {want!r}")
    print(f"clock: {checked} view time codes {start}..{stop} read back"
          f" (t = {start / VIEW_TCPS:.2f} to {stop / VIEW_TCPS:.2f} s)")

    links = Links(truth)
    robots = [p.GetName() for p in view.GetPrimAtPath("/World").GetChildren()
              if view.GetPrimAtPath(f"/World/{p.GetName()}/Status/LinkUp")]
    lamps = 0
    for robot in robots:
        up_lamp = view.GetPrimAtPath(f"/World/{robot}/Status/LinkUp").GetAttribute("visibility")
        for down, back in links.down_spans("robot", robot):
            for t, expect_up in ((down - 1, True), (down, False), (min(back, end) - 1, False), (back, True)):
                if t > end or (back >= NEVER and expect_up and t != down - 1):
                    continue
                shown = up_lamp.Get(t * VIEW_TCPS / DATA_TCPS) != "invisible"
                lamps += 1
                if shown != expect_up:
                    problems.append(f"{robot} link lamp at t = {t / 10:.1f} s: up shown {shown}, real link up {expect_up}")
    print(f"link lamps: {lamps} checks at the real cut edges of {', '.join(robots)}")
    moved = []
    for robot in robots:
        hand = view.GetPrimAtPath(f"/World/{robot}/Robot/Hand").GetAttribute("xformOp:translate")
        positions = {tuple(round(v, 3) for v in hand.Get(code)) for code in range(start, stop + 1, 3)}
        if len(positions) > 1:
            moved.append(robot)
    print(f"hands moving in the window: {', '.join(moved) or 'none'}")
    prims = sum(1 for _ in view.Traverse())
    print(f"prims: {prims}; view {view.GetTimeCodesPerSecond():g} tcps over data {data.GetTimeCodesPerSecond():g} tcps")
    for problem in problems[:20]:
        print("PROBLEM", problem)
    print("OK" if not problems else f"{len(problems)} problem(s)")
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
