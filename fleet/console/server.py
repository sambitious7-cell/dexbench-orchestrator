"""The console's web server: standard library http.server, bound to 127.0.0.1.

    GET  /, /static/app.css, /static/app.js     the page (a fixed list of files)
    GET  /api/runs                               every scenario and run, with a summary
    GET  /api/run/<name>                         the operations view: the orchestrator's events
    GET  /api/run/<name>/audit                   the audit view: audit.json and the hidden state
    POST /api/jobs   {"command": "run", "scenario": "<name>"} | {"command": "run-all"} | {"command": "test"}

A job request must carry the header X-Fleet-Console: 1. A page from another site cannot
send that header without a preflight this server never answers, so it cannot start jobs.
"""

from __future__ import annotations

import json
import re
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from .data import RunStore
from .jobs import JobError, Jobs

STATIC = Path(__file__).resolve().parent / "static"
FILES = {"index.html": "text/html", "app.css": "text/css", "app.js": "text/javascript"}
API_RUN = re.compile(r"/api/run/([^/]+)(/audit)?")
HEADER = "X-Fleet-Console"
MAX_BODY = 4096


class ConsoleServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address: tuple[str, int], store: RunStore, jobs: Jobs | None = None, quiet: bool = True):
        super().__init__(address, Handler)
        self.store, self.jobs, self.quiet = store, jobs or Jobs(store), quiet

    @property
    def url(self) -> str:
        host, port = self.server_address[:2]
        return f"http://{host}:{port}/"


class Handler(BaseHTTPRequestHandler):
    server: ConsoleServer
    server_version = "FleetConsole/1"

    def do_GET(self) -> None:
        path = urlsplit(self.path).path
        if path in ("/", "/index.html"):
            return self._file("index.html")
        if path.startswith("/static/"):
            return self._file(path[len("/static/"):])
        if path == "/api/runs":
            return self._json(200, {"entries": self.server.store.listing()})
        match = API_RUN.fullmatch(path)
        if match:
            name = unquote(match.group(1))
            data = self.server.store.audit(name) if match.group(2) else self.server.store.operations(name)
            return self._json(200, data) if data is not None else self._json(404, {"error": f"실행 기록 없음: {name}"})
        return self._json(404, {"error": "없는 주소"})

    def do_POST(self) -> None:
        if urlsplit(self.path).path != "/api/jobs":
            return self._json(404, {"error": "없는 주소"})
        if self.headers.get(HEADER) != "1":
            return self._json(403, {"error": f"{HEADER} 헤더가 없는 명령 요청은 받지 않습니다"})
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            return self._json(413, {"error": "요청이 너무 큽니다"})
        try:
            request = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(request, dict):
                raise ValueError
        except ValueError:
            return self._json(400, {"error": "JSON 객체가 아닙니다"})
        try:
            return self._json(200, self.server.jobs.run(request))
        except JobError as exc:
            return self._json(exc.status, {"error": exc.message})

    def _file(self, name: str) -> None:
        if name not in FILES:
            return self._json(404, {"error": "없는 파일"})
        self._send(200, FILES[name] + "; charset=utf-8", (STATIC / name).read_bytes())

    def _json(self, status: int, data: Any) -> None:
        self._send(status, "application/json; charset=utf-8", json.dumps(data, ensure_ascii=False).encode("utf-8"))

    def _send(self, status: int, content_type: str, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:
        if not self.server.quiet:
            super().log_message(format, *args)


def serve(store: RunStore, port: int = 8765, open_browser: bool = False, host: str = "127.0.0.1") -> int:
    try:
        server = ConsoleServer((host, port), store, quiet=False)
    except OSError as exc:
        print(f"error: {host}:{port}를 열 수 없습니다 ({exc}). --port로 다른 포트를 고르세요")
        return 2
    print(f"웹 콘솔: {server.url}  (실행 기록: {store.runs}, 끝내려면 Ctrl+C)")
    if open_browser:
        webbrowser.open(server.url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0
