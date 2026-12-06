"""Debug aid for tools/frames_check.py: crop one frame around the clock and mark where each segment
is sampled. C:\\isaacsim\\python.bat tools\\frames_mark.py captures\\...\\frame.0606.png out.png [--dexbench]"""

import sys
from pathlib import Path

from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from frames_check import chosen_layout, projector  # noqa: E402
from fleet.replay.usd import SEGMENTS, segment_centre  # noqa: E402

image = Image.open(sys.argv[1]).convert("RGB")
layout = chosen_layout("--dexbench" in sys.argv[3:])  # frames of the four DexBench rooms
project = projector(layout["camera"], *image.size)
draw = ImageDraw.Draw(image)
spots = [project(segment_centre(layout["clock"], k, s)) for k in range(4) for s in SEGMENTS]
for x, y in spots:
    draw.rectangle((x - 1, y - 1, x + 1, y + 1), outline=(255, 0, 255))
xs, ys = [x for x, _ in spots], [y for _, y in spots]
box = (max(min(xs) - 40, 0), max(min(ys) - 30, 0), min(max(xs) + 40, image.size[0]), min(max(ys) + 30, image.size[1]))
crop = image.crop(box)
crop.resize((crop.size[0] * 3, crop.size[1] * 3), Image.NEAREST).save(sys.argv[2])
print("crop", box, "spots x", min(xs), max(xs), "y", min(ys), max(ys))
