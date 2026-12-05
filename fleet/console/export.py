"""One run as one HTML file: the page, its CSS and JS, and the run's data inlined.

The file opens from disk without a server, so a reviewer can look at a run without Python.
It holds the same two data sets the server gives (operations, then audit) and shows no
command buttons. JSON is embedded with "</" escaped so it cannot close the script element.
"""

from __future__ import annotations

import json
from pathlib import Path

from .data import RunStore
from .server import STATIC

STYLE = '<link rel="stylesheet" href="static/app.css">'
SCRIPT = '<script src="static/app.js"></script>'


def export_html(store: RunStore, name: str, output: Path | None = None) -> Path:
    operations = store.operations(name)
    if operations is None:
        raise FileNotFoundError(f"{store.runs / name}: events.jsonl이 없습니다")
    data = {"operations": operations, "audit": store.audit(name)}
    page = (STATIC / "index.html").read_text(encoding="utf-8")
    css = (STATIC / "app.css").read_text(encoding="utf-8")
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    if STYLE not in page or SCRIPT not in page or "</script" in js.lower():
        raise ValueError("static/index.html or app.js changed shape; update fleet/console/export.py")
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    page = page.replace(STYLE, f"<style>\n{css}\n</style>")
    page = page.replace(SCRIPT, f'<script type="application/json" id="fleet-data">{payload}</script>\n<script>\n{js}\n</script>')
    path = Path(output) if output is not None else store.runs / name / "console.html"
    path.write_text(page, encoding="utf-8", newline="\n")
    return path
