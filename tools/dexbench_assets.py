"""Download DexBench environments from Hugging Face for the Isaac Sim replay (docs/stage-8.md).

    <dexbench>\\.venv\\Scripts\\python.exe tools\\dexbench_assets.py --dexbench <dexbench> e1_retail e2_logistics e3_manufacturing e4_hotel_fb

The assets are the public Hugging Face dataset RLWRLD/DexBench-assets, at the revision that the DexBench checkout
pins (reproducibility/assets.lock.json); no login is needed. Like the checkout's scripts/download_assets.sh --include,
it fetches the small shared files (indexes, scene views, documents) and, for each environment named, env/<name>/**
and the object_library packages that its scene views reference. Then DexBench's own receipt check compares the size
and SHA-256 of every selected file. Files go to <dexbench>/assets/, which DexBench's git ignores; nothing is copied
into this repository. Needs huggingface_hub (in a venv of its own) and the DexBench checkout (git clone, no submodules).
"""

import argparse
import re
import sys
import time
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("environments", nargs="+", help="e1_retail, e2_logistics, e3_manufacturing, e4_hotel_fb")
parser.add_argument("--dexbench", type=Path, required=True, help="the DexBench checkout (git clone of RLWRLD/DexBench)")
parser.add_argument("--package", action="append", default=[],
                    help="also an object_library package that DexBench places in code, not in a scene view (the retail"
                         " room's gondola, fridge, produce display, totes, cart and basket: fleet/replay/dexbench.toml)")
parser.add_argument("--include", action="append", default=[],
                    help="also files matching this pattern, relative to assets/ (the robot: embodiments/simready/rby1m_wujihand2_beta2/**)")
args = parser.parse_args()
root = args.dexbench.resolve()
sys.path.insert(0, str(root / "source" / "dexbench_arena"))
from dexbench_arena.assets.snapshot import file_mismatches, read_lock, read_receipt, selected_files, shared_files  # noqa: E402
from huggingface_hub import hf_hub_download, snapshot_download  # noqa: E402

lock = read_lock(root)
if lock is None:
    sys.exit(f"{root} has no reproducibility/assets.lock.json")
assets, repo, revision = root / "assets", lock["repo_id"], lock["revision"]
print(f"{repo}@{revision[:12]} -> {assets}", flush=True)
began = time.monotonic()
hf_hub_download(repo, "asset-upload-manifest.json", repo_type="dataset", revision=revision, local_dir=assets)
receipt = read_receipt(assets)
shared = shared_files(receipt)
snapshot_download(repo, repo_type="dataset", revision=revision, local_dir=assets, allow_patterns=shared)
REFERENCE = re.compile(r"object_library/([^/@\"]+)/")
include = []
for name in args.environments:
    views = [p for p in (assets / "env" / name).rglob("*.usda") if "views" in p.parts]
    if not views:
        sys.exit(f"the snapshot has no scene views under env/{name}")
    packages = sorted({m.group(1) for view in views for m in REFERENCE.finditer(view.read_text(encoding="utf-8", errors="replace"))})
    include += [f"env/{name}/**"] + [f"object_library/{package}/**" for package in packages]
    print(f"{name}: {len(views)} scene views, object_library packages: {', '.join(packages) or 'none'}", flush=True)
include += [f"object_library/{package}/**" for package in args.package] + args.include
snapshot_download(repo, repo_type="dataset", revision=revision, local_dir=assets, allow_patterns=shared + include)
chosen = selected_files(receipt, include)
problems = file_mismatches(assets, receipt, include)
print(f"{len(chosen)} files, {sum(r.get('size', 0) for r in chosen) / 1e6:.1f} MB, {time.monotonic() - began:.0f} s;"
      f" receipt check: {'OK' if not problems else f'{len(problems)} problem(s)'}")
for problem in problems[:10]:
    print("  ", problem)
sys.exit(1 if problems else 0)
