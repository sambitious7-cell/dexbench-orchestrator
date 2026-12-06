"""Render a replay window headless with Isaac Sim's Movie Capture backend (docs/stage-8.md, 확인 2).

    C:\\isaacsim\\python.bat tools\\isaac_render.py runs\\s5_concurrent\\replay_view_18.5-23.5.usda

The same capture the Movie Capture window runs (omni.kit.capture.viewport): camera /World/Camera,
range in seconds, fps 30, path tracing 16 spp. Frames go to captures/<run>_<window>/frame_frames/
frame.NNNN.png, numbered by view time code, so frame n shows t = n / 30 s; --mp4 also encodes
captures/<run>_<window>/frame.mp4 for the video editor.
"""

import argparse
import sys
import time
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("view", type=Path, help="replay_view_<start>-<end>.usda written by python -m fleet usd")
parser.add_argument("--fps", type=float, default=30)
parser.add_argument("--width", type=int, default=1280)
parser.add_argument("--height", type=int, default=720)
parser.add_argument("--out", type=Path, default=None, help="default: captures/<run>_<window>")
parser.add_argument("--mp4", action="store_true", help="also encode the frames into <out>/frame.mp4 (the png frames stay)")
parser.add_argument("--warmup", type=int, default=300, help="renderer updates before the capture starts")
parser.add_argument("--preroll", type=int, default=30, help="frames rendered before the window and not saved")
parser.add_argument("--preset", choices=("pt", "rt"), default="pt",
                    help="pt: path tracing, every frame accumulated from scratch (default); rt: RTX real-time")
parser.add_argument("--spp", type=int, default=16, help="path tracing samples per pixel per frame")
parser.add_argument("--settle", type=int, default=5, help="renderer updates at each frame's time before it is saved")
parser.add_argument("--camera", default="/World/Camera", help="camera prim to render through")
args = parser.parse_args()
view = args.view.resolve()
window = view.stem.removeprefix("replay_view_")
start_s, end_s = (float(v) for v in window.split("-"))
out = (args.out or Path(__file__).resolve().parents[1] / "captures" / f"{view.parent.name}_{window}").resolve()
out.mkdir(parents=True, exist_ok=True)

from isaacsim import SimulationApp  # noqa: E402

app = SimulationApp({"headless": True, "width": args.width, "height": args.height})
import omni.kit.app  # noqa: E402
import omni.timeline  # noqa: E402
import omni.usd  # noqa: E402

extensions = omni.kit.app.get_app().get_extension_manager()
for name in ("omni.kit.capture.viewport", "omni.videoencoding"):
    extensions.set_extension_enabled_immediate(name, True)
from omni.kit.capture.viewport import CaptureExtension, CaptureOptions, CaptureRangeType, CaptureRenderPreset  # noqa: E402
from omni.kit.viewport.utility import get_active_viewport  # noqa: E402

began = time.monotonic()
omni.usd.get_context().open_stage(str(view))
for _ in range(60):
    app.update()
timeline = omni.timeline.get_timeline_interface()
print(f"stage open: timeline {timeline.get_time_codes_per_seconds():g} time codes per second,"
      f" {timeline.get_start_time():.2f} to {timeline.get_end_time():.2f} s", flush=True)
viewport = get_active_viewport()
if viewport is not None:
    viewport.camera_path = args.camera
    viewport.resolution = (args.width, args.height)
# Warm the renderer up on the window before capturing. Without it the first captures queue up while RTX
# is still compiling and are all written with the same later image (the first smoke render did this).
timeline.set_current_time(start_s)
for _ in range(args.warmup):
    app.update()

options = CaptureOptions()
options.camera = args.camera
options.range_type = CaptureRangeType.SECONDS
options.start_time, options.end_time = start_s, end_s
options.capture_every_Nth_frames = 1  # the default (-1) captures a single frame
options.preroll_frames = args.preroll
options.real_time_settle_latency_frames = args.settle
options.fps = args.fps
options.res_width, options.res_height = args.width, args.height
# RTX real-time carries a temporal history across frames: in the smoke test a clock segment that was hidden
# sometimes faded out over several frames, so a frame could still show the previous t. Path tracing
# accumulates each frame from scratch, so a frame depends on its own time code only (docs/stage-8.md).
options.render_preset = CaptureRenderPreset.PATH_TRACE if args.preset == "pt" else CaptureRenderPreset.RAY_TRACE
options.path_trace_spp = args.spp
options.output_folder = str(out)
options.file_name = "frame"
options.file_name_num_pattern = ".####"
options.file_type = ".mp4" if args.mp4 else ".png"
options.overwrite_existing_frames = True
capture = CaptureExtension.get_instance()
capture.show_default_progress_window = False
capture.options = options
if not capture.start():
    print("capture did not start", flush=True)
    app.close()
    sys.exit(1)
rendered = time.monotonic()
while not capture.done:
    app.update()
expected = round((end_s - start_s) * args.fps)
for _ in range(120):  # frames are written asynchronously: let the last ones reach the disk
    app.update()
    if len(list(out.rglob("frame.*.png"))) >= expected:
        break
if args.mp4:  # the encoder runs after the last frame is written and keeps the png frames
    from omni.kit.capture.viewport.video_generation import VideoGenerationHelper  # noqa: E402

    for _ in range(6000):
        if VideoGenerationHelper().encoding_done and (out / "frame.mp4").exists():
            break
        app.update()
    video = out / "frame.mp4"
    print(f"video {video}: {video.stat().st_size if video.exists() else 'missing'} bytes", flush=True)
outputs = sorted(Path(p).name for p in (capture.get_outputs() or []))
frames = sorted(out.rglob("frame.*.png"))  # Movie Capture puts frames in <file name>_frames/, numbered t * fps
print(f"captured {len(frames)} png frame(s), outputs {outputs[:3]}{' ...' if len(outputs) > 3 else ''}", flush=True)
print(f"window {start_s} to {end_s} s at {args.fps:g} fps -> expected {expected} frames;"
      f" render {time.monotonic() - rendered:.0f} s, total {time.monotonic() - began:.0f} s; folder {out}", flush=True)
app.close()
