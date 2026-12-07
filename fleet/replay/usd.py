"""The executor's ground truth as a USD scene (docs/stage-8.md, docs/decisions.md D-56).

    replay.usda       the data: 1 time code = 1 tick = 0.1 s (timeCodesPerSecond = 10), whole run
    replay_view.usda  the stage to open in Isaac Sim: 30 time codes per second, sublayers the data
                      (USD rescales it, so view time code n is t = n / 30 s) and sets the window.
                      Movie Capture at its default fps ("Current (30)") then gives frame n = t * 30
It draws the hidden state, not what the orchestrator saw: the hand reaching per skill phase
(approach 30 %, work 40 %, retract 30 %), objects at their place or in the hand, the robot link as
actually cut, occlusions, applied faults, the operator's teleoperation, and t as a clock.
"""

from __future__ import annotations

import json
import math
import tomllib
from pathlib import Path
from typing import Any

from fleet.audit.hidden import NEVER, HiddenWorld, Links, occlusions, tick
from fleet.protocol import seconds

LAYOUT = Path(__file__).with_name("layout.toml")
DATA_TCPS, VIEW_TCPS = 10, 30
DEFAULT_SIZE = (0.14, 0.14, 0.14)
ROBOT_AT = (0.0, -0.9)  # where a robot stands in its cell unless the cell says otherwise, facing +y
LAMP = (-0.5, -1.2, 1.55)  # the link lamp, in cell coordinates
Vec = tuple[float, float, float]


class ReplayError(Exception):
    pass


def add(a: Vec, b: Vec) -> Vec:
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def lerp(a: Vec, b: Vec, f: float) -> Vec:
    return (a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f, a[2] + (b[2] - a[2]) * f)


def load_layout(path: Path = LAYOUT) -> dict[str, Any]:
    with Path(path).open("rb") as handle:
        return tomllib.load(handle)


class Path3:
    """A piecewise-linear path through (tick, position) keys, in time order."""

    def __init__(self, start: Vec):
        self.keys: list[tuple[int, Vec]] = [(0, start)]

    def key(self, t: int, p: Vec) -> None:
        if t < self.keys[-1][0]:
            raise ReplayError(f"path key at tick {t} before {self.keys[-1][0]}")
        if t == self.keys[-1][0]:
            self.keys[-1] = (t, p)
        else:
            self.keys.append((t, p))

    def at(self, t: float) -> Vec:
        if t <= self.keys[0][0]:
            return self.keys[0][1]
        for (t0, p0), (t1, p1) in zip(self.keys, self.keys[1:]):
            if t == t1:
                return p1  # a key time gives the key itself, not a rounded interpolation
            if t < t1:
                return lerp(p0, p1, (t - t0) / (t1 - t0))
        return self.keys[-1][1]

    def moving(self) -> list[tuple[int, int]]:
        """Tick spans in which the position changes."""
        return [(t0, t1) for (t0, p0), (t1, p1) in zip(self.keys, self.keys[1:]) if p0 != p1]

    def cut(self, t: int) -> None:
        """Drop the keys after tick t, keeping the position the path had then."""
        p = self.at(t)
        self.keys = [k for k in self.keys if k[0] <= t]
        if self.keys[-1][0] < t:
            self.keys.append((t, p))


def end_tick(truth: list[dict[str, Any]]) -> int:
    return next((tick(r) for r in reversed(truth) if r["kind"] == "FINAL"), max((tick(r) for r in truth), default=0))


class Replay:
    """Positions and visibility over time, from the truth record and the layout."""

    def __init__(self, truth: list[dict[str, Any]], layout: dict[str, Any] | None = None):
        self.layout = layout or load_layout()
        self.truth, self.world, self.links = truth, HiddenWorld(truth), Links(truth)
        self.end = end_tick(truth)
        self.robots = list(self.layout["cells"])
        known = {r["robot"] for r in truth if r.get("robot")}
        missing = sorted(known - set(self.robots))
        if missing:
            raise ReplayError(f"layout.toml has no cell for robot(s) {missing}")
        columns = int(self.layout.get("columns", len(self.robots)))
        rows = -(-len(self.robots) // columns)
        dx = float(self.layout.get("cell_spacing", 0.0))
        dy = float(self.layout.get("row_spacing", dx))
        cells = self.layout["cells"]
        grid = {robot: ((i % columns - (columns - 1) / 2) * dx, ((rows - 1) / 2 - i // columns) * dy, 0.0)
                for i, robot in enumerate(self.robots)}  # reading order; the first row is the far one
        self.origin = {robot: tuple(float(v) for v in cells[robot]["origin"]) if "origin" in cells[robot] else grid[robot]
                       for robot in self.robots}  # a cell may be placed explicitly (a DexBench room's corner)
        self.stand = {}  # robot -> (x, y, z, yaw): where it stands if the cell says so (D-59)
        for robot in self.robots:
            if "robot" in cells[robot]:
                x, y = (float(v) for v in cells[robot]["robot"]["at"])
                o = self.origin[robot]
                self.stand[robot] = (o[0] + x, o[1] + y, o[2], float(cells[robot]["robot"].get("yaw", 0.0)))
        self.hand = {robot: Path3(self.point(robot, "@home")) for robot in self.robots}
        self._motions()

    def on_robot(self, robot: str, local: Vec) -> Vec:
        """A point of the robot (home, shoulder, body, ...) given in cell coordinates for a robot at the default
        stand ROBOT_AT facing +y, moved and turned with the robot when its cell sets a stand of its own."""
        if robot not in self.stand:
            return add(self.origin[robot], local)
        x, y, z, _ = self.stand[robot]
        ox, oy = self.turn(robot, (local[0] - ROBOT_AT[0], local[1] - ROBOT_AT[1], 0.0))[:2]
        return (x + ox, y + oy, z + float(local[2]))

    def turn(self, robot: str, offset: Vec) -> Vec:
        """An offset in the robot's frame (x to its right, y ahead, z up) in stage axes."""
        yaw = self.stand[robot][3] if robot in self.stand else 0.0
        if not yaw:
            return tuple(float(v) for v in offset)
        c, s = math.cos(math.radians(yaw)), math.sin(math.radians(yaw))
        return (c * offset[0] - s * offset[1], s * offset[0] + c * offset[1], float(offset[2]))

    def point(self, robot: str, name: str) -> Vec:
        """A named anchor of the robot's cell, or @home, @front, @shoulder, in stage coordinates."""
        local = self.layout.get(name[1:]) if name.startswith("@") else self.layout["cells"][robot]["anchors"].get(name)
        if local is None:
            raise ReplayError(f"layout.toml: cell {robot} has no anchor {name!r}")
        local = tuple(float(v) for v in local)
        return self.on_robot(robot, local) if name.startswith("@") else add(self.origin[robot], local)

    def has_anchor(self, robot: str, name: str) -> bool:
        return name in self.layout["cells"][robot]["anchors"]

    def reach(self, robot: str, skill: str, args: dict[str, Any]) -> Vec:
        target = self.layout["reach"].get(skill, "@home")
        return self.point(robot, target if target.startswith("@") else args[target])

    def _motions(self) -> None:
        """The hand of each robot: reach the skill's target during approach, stay during work, then go
        back to home (a transport rests at its destination). The operator's teleoperation reaches the
        first subject it changes."""
        phase: dict[str, dict[str, int]] = {}
        for r in self.truth:
            if r["kind"] == "PHASE":
                phase.setdefault(r["cmd_id"], {})[r["phase"]] = tick(r)
            elif r["kind"] == "CMD_DONE":
                phase.setdefault(r["cmd_id"], {})["done"] = tick(r)
        started: dict[str, int] = {}
        for r in self.truth:
            if r["kind"] == "CMD_RECEIVED" and r["accepted"]:
                p = phase.get(r["cmd_id"], {})
                if {"work", "retract", "done"} - set(p):
                    continue  # the run ended before the robot finished it
                robot, t0 = r["robot"], tick(r)
                target = self.reach(robot, r["skill"], r["args"])
                rest = target if r["skill"] == "transport" else self.point(robot, "@home")
                self._move(robot, t0, [(p["work"], target), (p["retract"], target), (p["done"], rest)])
            elif r["kind"] == "OPERATOR" and r["phase"] == "teleop_start":
                started[r["ticket"]] = tick(r)
            elif r["kind"] == "OPERATOR" and r["phase"] == "teleop_end" and r["ticket"] in started:
                robot, t0, t1 = r["robot"], started.pop(r["ticket"]), tick(r)
                target = self._teleop_target(robot, r.get("changes", []), t0)
                reach = t0 + max(1, (t1 - t0) * 3 // 10)
                self._move(robot, t0, [(reach, target), (t1, target), (t1 + 5, self.point(robot, "@home"))])

    def _move(self, robot: str, t0: int, keys: list[tuple[int, Vec]]) -> None:
        path = self.hand[robot]
        if path.keys[-1][0] > t0:
            path.cut(t0)
        path.key(t0, path.at(t0))
        for t, p in keys:
            path.key(t, p)

    def _teleop_target(self, robot: str, changes: list[dict[str, Any]], t0: int) -> Vec:
        for change in changes:
            subject = change["subject"]
            place = self.world.value(subject, "place", t0)
            if isinstance(place, str) and self.has_anchor(robot, place):
                return self.point(robot, place)
            if self.has_anchor(robot, subject):
                return self.point(robot, subject)
        return self.point(robot, "@front")

    # --- objects ----------------------------------------------------------------------------

    def objects(self) -> dict[str, str]:
        """Subject -> robot cell, for every subject the world gives a place."""
        found = {}
        for subject, fields in self.world.initial.items():
            place = fields.get("place")
            if place is None:
                continue
            cells = [robot for robot in self.robots if self.has_anchor(robot, place)]
            if len(cells) != 1:
                raise ReplayError(f"layout.toml: initial place {place!r} of {subject} must be an anchor of exactly one cell")
            found[subject] = cells[0]
        return found

    def size(self, subject: str) -> Vec:
        return tuple(float(v) for v in self.layout.get("objects", {}).get(subject, {}).get("size", DEFAULT_SIZE))

    def color(self, subject: str) -> Vec:
        return tuple(float(v) for v in self.layout.get("objects", {}).get(subject, {}).get("color", (0.8, 0.8, 0.8)))

    def holder(self, subject: str, robot: str, t: int) -> str | None:
        """The robot whose hand the subject follows at tick t, or None when it sits at an anchor."""
        if self.world.value(robot, "holding", t) == subject:
            return robot
        place = self.world.value(subject, "place", t)
        return place[: -len(".hand")] if isinstance(place, str) and place.endswith(".hand") else None

    def object_path(self, subject: str, robot: str) -> Path3:
        moments = {0, self.end} | {t for t, change in self.world.changes if change["subject"] in (subject, robot)}
        moments |= {t for t, _ in self.hand[robot].keys if t <= self.end}
        half = self.size(subject)[2] / 2
        below_hand, on_anchor = (0.0, 0.0, -0.06 - half), (0.0, 0.0, half)

        def where(t: float) -> tuple[str, Vec]:
            who = self.holder(subject, robot, math.floor(t))
            if who is not None:
                return f"hand {who}", add(self.hand[who].at(t), below_hand)
            place = self.world.value(subject, "place", math.floor(t))
            return f"at {place}", add(self.point(robot, place), on_anchor)

        times = sorted(moments)
        path = Path3(where(0)[1])
        mode = where(0)[0]
        for t in times[1:]:
            now, p = where(t)
            if now != mode:  # it changes hands or places at tick t: hold the old pose until just before
                if t - 0.01 > path.keys[-1][0]:
                    path.key(t - 0.01, where(t - 0.01)[1])
                mode = now
            path.key(t, p)
        return path

    # --- what is shown when ----------------------------------------------------------------

    def lamp(self, robot: str) -> Vec:
        """The robot's link lamp: green while its link is up, red while the executor has it cut."""
        return add(self.origin[robot], tuple(float(v) for v in self.layout["cells"][robot].get("lamp", LAMP)))

    def link_changes(self, robot: str) -> list[tuple[int, bool]]:
        """(tick, up) of the robot's own link as the executor cut it."""
        found = [(0, True)]
        for start, end in self.links.down_spans("robot", robot):
            found += [(start, False)] + ([(end, True)] if end < NEVER else [])
        return found

    def occlusion_spans(self, robot: str) -> list[tuple[int, int, str]]:
        """(start, end, first anchored subject) of every occlusion in the robot's cell."""
        spans = []
        for o in occlusions(self.truth):
            if o.robot == robot:
                subject = next((s for s in sorted(o.subjects) if self.has_anchor(robot, s)), None)
                if subject is None:
                    subject = next((s for s in sorted(o.subjects) if s in self.objects()), robot)
                spans.append((o.start, min(o.end, self.end), subject))
        return spans

    def teleop_spans(self, robot: str) -> list[tuple[int, int]]:
        starts, spans = {}, []
        for r in self.truth:
            if r["kind"] == "OPERATOR" and r["robot"] == robot and r["phase"] == "teleop_start":
                starts[r["ticket"]] = tick(r)
            elif r["kind"] == "OPERATOR" and r["robot"] == robot and r["phase"] == "teleop_end":
                spans.append((starts.pop(r["ticket"], tick(r)), tick(r)))
        return spans + [(t, self.end) for t in starts.values()]

    def fault_ticks(self, robot: str) -> list[int]:
        return [tick(r) for r in self.truth if r["kind"] == "FAULT" and r["robot"] == robot]


# --- the clock: t as seven-segment digits, so every rendered frame shows its virtual time ---------

SEGMENTS = {  # segment -> (x, z) centre in a unit digit 1 wide and 2 high, and whether it is horizontal
    "a": ((0.5, 2.0), True), "b": ((1.0, 1.5), False), "c": ((1.0, 0.5), False), "d": ((0.5, 0.0), True),
    "e": ((0.0, 0.5), False), "f": ((0.0, 1.5), False), "g": ((0.5, 1.0), True),
}
DIGITS = {"0": "abcdef", "1": "bc", "2": "abged", "3": "abgcd", "4": "fgbc", "5": "afgcd", "6": "afgedc",
          "7": "abc", "8": "abcdefg", "9": "abcdfg", " ": ""}


def clock_text(t: int) -> str:
    """Tick t as the five characters the clock shows: '  0.0' to '999.9'."""
    return f"{t // 10:>3d}{t % 10}" if t < 10000 else "9999"


def clock_lit(t: int) -> dict[tuple[int, str], bool]:
    """(digit position 0..3, segment) -> lit, for tick t. Positions: hundreds, tens, ones, tenths."""
    text = clock_text(t)
    return {(k, s): s in DIGITS[text[k]] for k in range(4) for s in SEGMENTS}


# --- USDA text -------------------------------------------------------------------------------

def num(v: float) -> str:
    text = f"{round(v, 4):.4f}".rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


def vec(p: Vec) -> str:
    return f"({num(p[0])}, {num(p[1])}, {num(p[2])})"


def code(t: float) -> str:
    return num(t)


class Usda:
    def __init__(self) -> None:
        self.lines: list[str] = []
        self.depth = 0

    def line(self, text: str) -> None:
        self.lines.append("    " * self.depth + text)

    def open(self, kind: str, name: str, material: str | None = None, extra: list[str] = ()) -> None:
        meta = ' (\n' + "    " * (self.depth + 1) + 'prepend apiSchemas = ["MaterialBindingAPI"]\n' + "    " * self.depth + ")" if material else ""
        self.line(f'def {kind} "{name}"{meta}')
        self.line("{")
        self.depth += 1
        if material:
            self.line(f"rel material:binding = </World/Looks/{material}>")
        for text in extra:
            self.line(text)

    def close(self) -> None:
        self.depth -= 1
        self.line("}")

    def samples(self, kind: str, name: str, values: list[tuple[float, str]]) -> None:
        self.line(f"{kind} {name}.timeSamples = {{")
        for t, value in values:
            self.line(f"    {code(t)}: {value},")
        self.line("}")

    def xform(self, translate: Vec | None = None, scale: Vec | None = None, rotate: Vec | None = None,
              moving: list[tuple[float, Vec]] | None = None) -> None:
        order = []
        if moving is not None:
            self.samples("double3", "xformOp:translate", [(t, vec(p)) for t, p in moving])
            order.append('"xformOp:translate"')
        elif translate is not None:
            self.line(f"double3 xformOp:translate = {vec(translate)}")
            order.append('"xformOp:translate"')
        if rotate is not None:
            self.line(f"float3 xformOp:rotateXYZ = {vec(rotate)}")
            order.append('"xformOp:rotateXYZ"')
        if scale is not None:
            self.line(f"float3 xformOp:scale = {vec(scale)}")
            order.append('"xformOp:scale"')
        self.line(f"uniform token[] xformOpOrder = [{', '.join(order)}]")

    def visibility(self, changes: list[tuple[int, bool]]) -> None:
        self.samples("token", "visibility", [(t, '"inherited"' if on else '"invisible"') for t, on in changes])


# --- the scene ---------------------------------------------------------------------------------

PALETTE = {  # name -> (diffuse colour, glows)
    "Ground": ((0.09, 0.1, 0.12), False), "Stand": ((0.22, 0.24, 0.27), False), "Disc": ((0.42, 0.44, 0.48), False),
    "Robot": ((0.5, 0.55, 0.63), False), "Hand": ((1.0, 0.62, 0.1), False),
    "LinkUp": ((0.15, 0.85, 0.3), True), "LinkDown": ((0.95, 0.15, 0.12), True),
    "Occluder": ((0.04, 0.04, 0.05), False), "Teleop": ((0.74, 0.55, 1.0), True), "Fault": ((0.97, 0.35, 0.65), True),
    "ClockOn": ((1.0, 0.82, 0.25), True), "ClockPanel": ((0.04, 0.04, 0.06), False),
}
DIGIT_X = (0.0, 1.24, 2.48, 4.16)  # hundreds, tens, ones, tenths, in clock scales; the point sits before the tenths
APERTURE = (20.955, 11.787)  # mm, 16:9 like the capture


def name_of(text: str) -> str:
    safe = "".join(c if c.isalnum() or c == "_" else "_" for c in text)
    return safe if safe[:1].isalpha() or safe[:1] == "_" else "_" + safe


def material(usd: Usda, name: str, color: Vec, glows: bool) -> None:
    usd.open("Material", name, extra=[f"token outputs:surface.connect = </World/Looks/{name}/Shader.outputs:surface>"])
    usd.open("Shader", "Shader", extra=['uniform token info:id = "UsdPreviewSurface"', f"color3f inputs:diffuseColor = {vec(color)}",
                                        "float inputs:roughness = 0.55",
                                        f"color3f inputs:emissiveColor = {vec(color) if glows else vec((0, 0, 0))}",
                                        "token outputs:surface"])
    usd.close()
    usd.close()


def box(usd: Usda, name: str, look: str, at: Vec | None = None, size: Vec = (1, 1, 1),
        moving: list[tuple[float, Vec]] | None = None, shown: list[tuple[int, bool]] | None = None, turn: float = 0.0) -> None:
    """A box `size` wide, turned `turn` degrees about Z (0: its x along the stage's x)."""
    usd.open("Cube", name, look, ["double size = 1"])
    usd.xform(translate=at, scale=size, moving=moving, rotate=(0.0, 0.0, turn) if turn else None)
    if shown is not None:
        usd.visibility(shown)
    usd.close()


def ball(usd: Usda, name: str, look: str, radius: float, at: Vec | None = None,
         moving: list[tuple[float, Vec]] | None = None, shown: list[tuple[int, bool]] | None = None) -> None:
    usd.open("Sphere", name, look, [f"double radius = {num(radius)}"])
    usd.xform(translate=at, moving=moving)
    if shown is not None:
        usd.visibility(shown)
    usd.close()


def rod(usd: Usda, name: str, look: str, radius: float, height: float, at: Vec,
        shown: list[tuple[int, bool]] | None = None) -> None:
    usd.open("Cylinder", name, look, [f"double radius = {num(radius)}", f"double height = {num(height)}", 'uniform token axis = "Z"'])
    usd.xform(translate=at)
    if shown is not None:
        usd.visibility(shown)
    usd.close()


def spans_to_changes(spans: list[tuple[int, int]]) -> list[tuple[int, bool]]:
    """Visibility samples that show an item only inside the spans."""
    changes: list[tuple[int, bool]] = [(0, False)]
    for start, end in sorted(spans):
        changes = [c for c in changes if c[0] != start] + [(start, True), (end, False)]
    return sorted(dict(changes).items())


def write_clock(usd: Usda, end: int, clock: dict[str, Any], name: str = "Clock") -> None:
    """t in seconds with one decimal, as lit segments that change every 0.1 s (one time code). The digits face -y,
    turned by the clock's `yaw` (degrees about Z, around its `at`) so a camera from another side can read them."""
    s, (x0, y0, z0) = float(clock["scale"]), tuple(float(v) for v in clock["at"])
    yaw = float(clock.get("yaw", 0.0))
    usd.open("Xform", name)
    left, right = x0 - 0.6 * s, x0 + (DIGIT_X[3] + 1) * s + 0.6 * s  # the panel's margins grow with the digits
    box(usd, "Panel", "ClockPanel", around(clock, ((left + right) / 2, y0 + 0.06, z0 + s)), (right - left, 0.04, 2 * s + 0.8 * s), turn=yaw)
    box(usd, "Point", "ClockOn", around(clock, (x0 + (DIGIT_X[2] + 1 + DIGIT_X[3]) * s / 2, y0, z0)), (0.15 * s, 0.03, 0.15 * s), turn=yaw)
    lit = [clock_lit(t) for t in range(end + 1)]
    for k in range(len(DIGIT_X)):
        for segment, ((sx, sz), flat) in SEGMENTS.items():
            changes = [(0, lit[0][(k, segment)])]
            changes += [(t, lit[t][(k, segment)]) for t in range(1, end + 1) if lit[t][(k, segment)] != lit[t - 1][(k, segment)]]
            size = (0.8 * s, 0.03, 0.18 * s) if flat else (0.18 * s, 0.03, 0.8 * s)
            box(usd, f"D{k}{segment}", "ClockOn", segment_centre(clock, k, segment), size, shown=changes, turn=yaw)
    usd.close()


def around(clock: dict[str, Any], p: Vec) -> Vec:
    """p turned by the clock's yaw about its `at` (no change for an unturned clock)."""
    yaw = float(clock.get("yaw", 0.0))
    if not yaw:
        return p
    x0, y0 = (float(v) for v in clock["at"][:2])
    c, s = math.cos(math.radians(yaw)), math.sin(math.radians(yaw))
    return (x0 + c * (p[0] - x0) - s * (p[1] - y0), y0 + s * (p[0] - x0) + c * (p[1] - y0), p[2])


def segment_centre(clock: dict[str, Any], k: int, segment: str) -> Vec:
    """Where segment `segment` of clock digit k sits in the stage (tools/frames_check.py reads the render there)."""
    s, (x0, y0, z0) = float(clock["scale"]), tuple(float(v) for v in clock["at"])
    (sx, sz), _ = SEGMENTS[segment]
    return around(clock, (x0 + (DIGIT_X[k] + sx) * s, y0, z0 + sz * s))


def write_cell(usd: Usda, replay: Replay, robot: str) -> None:
    origin, cell = replay.origin[robot], replay.layout["cells"][robot]
    usd.open("Xform", robot)
    if cell.get("floor", True):  # a DexBench room has its own floor and fixtures (D-59)
        box(usd, "Floor", f"Floor_{robot}", add(origin, (0, 0.1, -0.02)), (3.3, 3.3, 0.04))
    for anchor, local in sorted(cell["anchors"].items()) if cell.get("stands", True) else ():
        x, y, z = add(origin, tuple(float(v) for v in local))
        rod(usd, f"Stand_{name_of(anchor)}", "Stand", 0.025, z, (x, y, z / 2))
        rod(usd, f"Disc_{name_of(anchor)}", "Disc", 0.12, 0.02, (x, y, z - 0.01))
    usd.open("Xform", "Robot")
    if cell.get("body", True):  # a DexBench robot model can stand in for the body and head (dexbench.toml [robot_model])
        usd.open("Capsule", "Body", "Robot", ["double radius = 0.16", "double height = 0.7", 'uniform token axis = "Z"'])
        usd.xform(translate=replay.on_robot(robot, (0, -0.9, 0.55)))
        usd.close()
        ball(usd, "Head", "Robot", 0.13, replay.on_robot(robot, (0, -0.9, 1.3)))
    hand = replay.hand[robot]
    shoulder = replay.point(robot, "@shoulder")
    for i, share in enumerate((0.25, 0.5, 0.75)):
        ball(usd, f"Arm{i}", "Robot", 0.045, moving=[(t, lerp(shoulder, p, share)) for t, p in hand.keys])
    ball(usd, "Hand", "Hand", 0.065, moving=list(hand.keys))
    usd.close()
    usd.open("Xform", "Objects")
    for subject, cell in sorted(replay.objects().items()):
        if cell == robot:
            box(usd, name_of(subject), f"Obj_{name_of(subject)}", size=replay.size(subject),
                moving=list(replay.object_path(subject, robot).keys))
    usd.close()
    usd.open("Xform", "Status")
    lamp, radius = replay.lamp(robot), float(replay.layout.get("lamp_radius", 0.09))
    rod(usd, "Pole", "Stand", round(radius / 6, 4), lamp[2] - 0.05, (lamp[0], lamp[1], (lamp[2] - 0.05) / 2))
    changes = replay.link_changes(robot)
    ball(usd, "LinkUp", "LinkUp", radius, lamp, shown=changes)
    ball(usd, "LinkDown", "LinkDown", radius, lamp, shown=[(t, not up) for t, up in changes])
    for i, (start, end, subject) in enumerate(replay.occlusion_spans(robot)):
        where = replay.point(robot, subject) if replay.has_anchor(robot, subject) else add(origin, (0, 0, 1.0))
        turn = replay.stand[robot][3] if robot in replay.stand else 0.0  # the plate stands between the robot and the spot
        box(usd, f"Occluder{i}", "Occluder", add(where, replay.turn(robot, (0, -0.22, 0.2))), (0.42, 0.04, 0.42),
            shown=spans_to_changes([(start, end)]), turn=turn)
    teleop = spans_to_changes(replay.teleop_spans(robot))
    head = float(replay.layout["cells"][robot].get("head_z", 1.3))  # the markers float just above the robot's head
    rod(usd, "TeleopRing", "Teleop", 0.42, 0.03, replay.on_robot(robot, (0, -0.9, 0.02)), shown=teleop)
    ball(usd, "TeleopHalo", "Teleop", 0.05, replay.on_robot(robot, (0, -0.9, head + 0.25)), shown=teleop)
    faults = spans_to_changes([(t, t + 10) for t in replay.fault_ticks(robot)])
    ball(usd, "Fault", "Fault", 0.08, replay.on_robot(robot, (0.3, -0.9, head + 0.3)), shown=faults)
    usd.close()
    usd.close()


def data_layer(replay: Replay, title: str) -> str:
    """replay.usda: the whole run, 1 time code = 1 tick = 0.1 s."""
    usd = Usda()
    usd.lines += ["#usda 1.0", "(", f'    doc = "{title}: executor ground truth replayed after the run (fleet/replay/usd.py)"',
                  '    defaultPrim = "World"', "    metersPerUnit = 1", '    upAxis = "Z"',
                  f"    timeCodesPerSecond = {DATA_TCPS}", f"    framesPerSecond = {DATA_TCPS}",
                  "    startTimeCode = 0", f"    endTimeCode = {replay.end}", ")", ""]
    usd.open("Xform", "World")
    usd.open("Scope", "Looks")
    for name, (color, glows) in PALETTE.items():
        material(usd, name, color, glows)
    for robot in replay.robots:
        if replay.layout["cells"][robot].get("floor", True):
            material(usd, f"Floor_{robot}", tuple(float(v) for v in replay.layout["cells"][robot]["tint"]), False)
    for subject in sorted(replay.objects()):
        material(usd, f"Obj_{name_of(subject)}", replay.color(subject), False)
    usd.close()
    lights = replay.layout.get("lights", {})
    usd.open("DomeLight", "Dome", extra=[f"float inputs:intensity = {num(float(lights.get('dome', 350)))}",
                                         f"color3f inputs:color = {vec(tuple(float(v) for v in lights.get('dome_color', (0.55, 0.6, 0.7))))}"])
    usd.close()
    usd.open("DistantLight", "Sun", extra=[f"float inputs:intensity = {num(float(lights.get('sun', 2200)))}", "float inputs:angle = 1"])
    usd.xform(rotate=tuple(float(v) for v in lights.get("sun_rotate", (35.0, 0.0, 30.0))))
    usd.close()
    write_camera(usd, "Camera", replay.layout["camera"])
    for name, camera in replay.layout.get("cameras", {}).items():  # close-ups (fleet/replay/dexbench.toml)
        write_camera(usd, name, camera)
    box(usd, "Ground", "Ground", (0, 0, -0.06), (40, 40, 0.04))
    write_clock(usd, replay.end, replay.layout["clock"])
    for name, clock in replay.layout.get("clocks", {}).items():
        write_clock(usd, replay.end, clock, name)
    for robot in replay.robots:
        write_cell(usd, replay, robot)
    usd.close()
    return "\n".join(usd.lines) + "\n"


def look_at(eye: Vec, target: Vec) -> Vec:
    """xformOp:rotateXYZ (degrees) of a camera at `eye` looking at `target` with +Z up. A USD camera looks down its
    -Z axis: the tilt about X raises the view from straight down, then the turn about Z sets its heading."""
    dx, dy, dz = (float(t) - float(e) for t, e in zip(target, eye))
    tilt = 90.0 - math.degrees(math.atan2(-dz, math.hypot(dx, dy)))
    return (round(tilt, 4), 0.0, round(math.degrees(math.atan2(dy, dx)) - 90.0, 4))


def write_camera(usd: Usda, name: str, camera: dict[str, Any]) -> None:
    """A camera at `at` turned by `rotate`, or at `eye` looking at `target`."""
    near, far = (float(v) for v in camera.get("clipping", (0.1, 1000)))
    usd.open("Camera", name, extra=[f"float focalLength = {num(float(camera['focal']))}", f"float horizontalAperture = {APERTURE[0]}",
                                    f"float verticalAperture = {APERTURE[1]}", f"float2 clippingRange = ({num(near)}, {num(far)})"])
    if "eye" in camera:
        eye = tuple(float(v) for v in camera["eye"])
        usd.xform(translate=eye, rotate=look_at(eye, tuple(float(v) for v in camera["target"])))
    else:
        usd.xform(translate=tuple(float(v) for v in camera["at"]), rotate=tuple(float(v) for v in camera["rotate"]))
    usd.close()


def view_layer(data_name: str, start: float, end: float, sublayers: list[str] | None = None, camera: str | None = None) -> str:
    """The stage to open in Isaac Sim: 30 time codes per second over the data layer (10 per second).
    USD rescales the sublayer by its time codes per second, so time in seconds is kept: view time
    code n is t = n / 30 s whatever rate the timeline is switched to (docs/stage-8.md). `camera` is the
    one Isaac Sim's viewport opens the stage with (Kit reads customLayerData cameraSettings:boundCamera)."""
    bound = ["    customLayerData = {", "        dictionary cameraSettings = {", f'            string boundCamera = "{camera}"',
             "        }", "    }"] if camera else []
    layers = ", ".join(f"@./{name}@" for name in (sublayers or [data_name]))
    return "\n".join([
        "#usda 1.0", "(", *bound, f'    doc = "Isaac Sim view of {data_name}: t = {start:.1f} to {end:.1f} s"', '    defaultPrim = "World"',
        "    metersPerUnit = 1", '    upAxis = "Z"', f"    timeCodesPerSecond = {VIEW_TCPS}", f"    framesPerSecond = {VIEW_TCPS}",
        f"    startTimeCode = {num(start * VIEW_TCPS)}", f"    endTimeCode = {num(end * VIEW_TCPS)}",
        f"    subLayers = [{layers}]", ")", ""]) + "\n"


def write_replay(run_dir: Path | str, start: float | None = None, end: float | None = None,
                 layout: dict[str, Any] | None = None) -> tuple[Path, Path, Replay]:
    """Write runs/<name>/replay.usda and the view for the window [start, end] seconds."""
    run_dir = Path(run_dir)
    truth = [json.loads(line) for line in (run_dir / "truth.jsonl").read_text(encoding="utf-8").splitlines() if line]
    replay = Replay(truth, layout)
    start = 0.0 if start is None else start
    end = seconds(replay.end) if end is None else end
    if not 0 <= start < end <= seconds(replay.end):
        raise ReplayError(f"window must lie in 0.0 to {seconds(replay.end)} s, got {start} to {end}")
    data = run_dir / "replay.usda"
    data.write_text(data_layer(replay, run_dir.name), encoding="utf-8", newline="\n")
    view = run_dir / f"replay_view_{start:.1f}-{end:.1f}.usda"
    view.write_text(view_layer(data.name, start, end), encoding="utf-8", newline="\n")
    return data, view, replay
