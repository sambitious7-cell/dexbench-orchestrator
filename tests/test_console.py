"""Stage 7: the read-only web console (docs/stage-7.md, 검증 1–4)."""

import json
import re
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from fleet.audit import FAULT_KEYS
from fleet.console.data import HEAD, RunStore
from fleet.console.export import export_html
from fleet.console.jobs import JobError, Jobs
from fleet.console.server import STATIC, ConsoleServer
from fleet.orchestrator.log import format_event
from tests.scenario_runs import ALL, SCENARIOS, _TMP, events, result, truth

EXECUTOR_KINDS = {"INIT", "FINAL", "EFFECT", "FAULT", "OCCLUSION", "CMD_RECEIVED", "CMD_DONE", "DROP", "PHASE"}


def shared_store():
    for name in ALL:
        result(name)  # every scenario has run into the shared temporary runs folder
    return RunStore(Path(_TMP.name), SCENARIOS)


def plain(event):
    return {k: v for k, v in event.items() if k not in ("text", "more")}


class OperationsViewTest(unittest.TestCase):
    """1. The operations view is the orchestrator's log as written, with the CLI's text, and nothing hidden."""

    def setUp(self):
        self.store = shared_store()

    def test_it_is_the_event_log_with_the_command_line_text(self):
        for name in ("s1_normal", "s5_concurrent", "x7_operator_contention"):
            view = self.store.operations(name)
            self.assertEqual(events(name), [plain(e) for e in view["events"]], name)
            for e in view["events"]:
                lines = format_event(plain(e))
                self.assertEqual((lines[0][HEAD:], [line[HEAD - 1:] for line in lines[1:]]), (e["text"], e["more"]))
            self.assertEqual([("RT", "retail"), ("LG", "logistics"), ("MF", "manufacturing"), ("HT", "hotel")],
                             [(r["id"], r["domain"]) for r in view["robots"]])
            self.assertEqual(events(name)[-1]["t"], view["end"])

    def test_it_holds_no_fault_and_no_executor_record(self):
        for name in ALL:
            view = self.store.operations(name)
            text = json.dumps(view["events"], ensure_ascii=False)
            for fault in truth(name)[0]["faults"]:
                self.assertNotIn(fault["fault"], text, name)
            for e in view["events"]:
                self.assertFalse((FAULT_KEYS | {"world", "changes"}) & set(e), (name, e["kind"]))
                self.assertNotIn(e["kind"], EXECUTOR_KINDS, name)
            self.assertEqual({"name", "description", "robots", "end", "events"}, set(view), name)

    def test_the_listing_has_every_scenario_with_its_audit(self):
        entries = {e["name"]: e for e in self.store.listing()}
        for name in ALL:
            entry = entries[name]
            self.assertEqual((True, True, 12, 12), (entry["scenario"], entry["run"], entry["done"], entry["planned"]), name)
            self.assertEqual((True, True, 0), (entry["audit"]["passed"], entry["audit"]["expected"], entry["audit"]["errors"]), name)
        self.assertEqual(1, entries["x1_torque_at_boundary"]["audit"]["unknown"])

    def test_names_outside_the_runs_folder_are_refused(self):
        for name in ("..", "../runs", "s1_normal/../s2_confirmed_failure", "", "nope", "/etc", "a" * 200):
            self.assertIsNone(self.store.operations(name), name)
            self.assertIsNone(self.store.audit(name), name)


class AuditViewTest(unittest.TestCase):
    """2. The audit view, asked for separately, carries the audit and the hidden state from truth.jsonl."""

    def setUp(self):
        self.store = shared_store()

    def test_real_link_cuts_occlusions_and_teleoperation(self):
        hidden = self.store.audit("s4c_fasten_done")["hidden"]
        cuts = [(r["t"], r["up"]) for r in truth("s4c_fasten_done") if r["kind"] == "LINK"]
        self.assertEqual([(cuts[0][0], False), (cuts[1][0], True)], cuts)
        self.assertEqual([("MF", "robot", cuts[0][0], cuts[1][0])], [(l["robot"], l["path"], l["down"], l["up"]) for l in hidden["links"]])
        self.assertEqual([("MF", ["bracket_1.S4"])], [(o["robot"], o["subjects"]) for o in hidden["occlusions"]])
        self.assertEqual(truth("s4c_fasten_done")[0]["faults"], hidden["injected"])
        [teleop] = self.store.audit("s5_concurrent")["hidden"]["teleop"]
        phases = {r["phase"]: r["t"] for r in truth("s5_concurrent") if r["kind"] == "OPERATOR"}
        self.assertEqual(("HT", "TK-001", phases["teleop_start"], phases["teleop_end"], "DONE"),
                         (teleop["robot"], teleop["ticket"], teleop["start"], teleop["end"], teleop["status"]))
        self.assertEqual(2, len(self.store.audit("s5_concurrent")["hidden"]["faults"]))  # the two slipped grasps

    def test_it_carries_the_audit_as_written(self):
        view = self.store.audit("x1_torque_at_boundary")
        written = json.loads((result("x1_torque_at_boundary").out_dir / "audit.json").read_text(encoding="utf-8"))
        self.assertEqual(written, view["audit"])
        self.assertEqual("정당한 모름", view["labels"]["results"]["ABSTAINED"])
        self.assertIn("decision", view["labels"]["checks"])


class JobsTest(unittest.TestCase):
    """3. The buttons run the existing commands and nothing else."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.jobs = Jobs(RunStore(Path(self.tmp.name), SCENARIOS))

    def tearDown(self):
        self.tmp.cleanup()

    def test_only_run_run_all_and_test(self):
        kind, args = self.jobs.command({"command": "run", "scenario": "s1_normal"})
        self.assertEqual(["-m", "fleet", "run", "scenarios/s1_normal.toml", "--quiet", "--out", str(Path(self.tmp.name) / "s1_normal")], args)
        self.assertEqual(["-m", "fleet", "run-all", "--out", self.tmp.name], self.jobs.command({"command": "run-all", "record": True})[1])
        self.assertEqual(["-m", "unittest"], self.jobs.command({"command": "test"})[1])
        for request in ({"command": "record"}, {"command": "run-all --record"}, {"command": "run", "scenario": "../site"},
                        {"command": "run", "scenario": "s1_normal.toml"}, {"command": "run"}, {}):
            with self.assertRaises(JobError, msg=request) as caught:
                self.jobs.command(request)
            self.assertEqual(400, caught.exception.status)

    def test_one_command_at_a_time(self):
        self.jobs._lock.acquire()
        try:
            with self.assertRaises(JobError) as caught:
                self.jobs.run({"command": "test"})
            self.assertEqual(409, caught.exception.status)
        finally:
            self.jobs._lock.release()


class ServerTest(unittest.TestCase):
    """3. The page, the API, and what it refuses."""

    @classmethod
    def setUpClass(cls):
        shared_store()
        cls.tmp = tempfile.TemporaryDirectory()
        for name in ("s5_concurrent",):  # a runs folder of the test's own, so a job writes nowhere else
            source, target = result(name).out_dir, Path(cls.tmp.name) / name
            target.mkdir()
            for file in ("events.jsonl", "truth.jsonl", "audit.json"):
                (target / file).write_bytes((source / file).read_bytes())
        cls.server = ConsoleServer(("127.0.0.1", 0), RunStore(Path(cls.tmp.name), SCENARIOS))
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.tmp.cleanup()

    def call(self, path, body=None, header=True):
        request = urllib.request.Request(self.server.url.rstrip("/") + path, data=body)
        if body is not None:
            request.add_header("Content-Type", "application/json")
            if header:
                request.add_header("X-Fleet-Console", "1")
        try:
            with urllib.request.urlopen(request, timeout=120) as response:
                return response.status, response.headers.get("Content-Type"), response.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.headers.get("Content-Type"), exc.read()

    def test_the_page_and_its_three_files(self):
        status, kind, page = self.call("/")
        self.assertEqual((200, "text/html; charset=utf-8"), (status, kind))
        self.assertIn("DexBench Operations Console", page.decode("utf-8"))
        self.assertEqual(200, self.call("/static/app.js")[0])
        self.assertEqual(200, self.call("/static/app.css")[0])
        for path in ("/static/server.py", "/static/../data.py", "/static/%2e%2e/data.py", "/fleet/console/data.py"):
            self.assertEqual(404, self.call(path)[0], path)

    def test_the_two_views_come_from_separate_requests(self):
        status, _, body = self.call("/api/run/s5_concurrent")
        self.assertEqual(200, status)
        self.assertEqual({"name", "description", "robots", "end", "events"}, set(json.loads(body)))  # no audit, no hidden state
        status, _, body = self.call("/api/run/s5_concurrent/audit")
        self.assertEqual((200, True), (status, json.loads(body)["hidden"] is not None))
        self.assertEqual(404, self.call("/api/run/x1_torque_at_boundary")[0])  # not in this runs folder
        self.assertEqual(404, self.call("/api/run/..%2F..%2Fscenarios")[0])
        names = [e["name"] for e in json.loads(self.call("/api/runs")[2])["entries"]]
        self.assertEqual(sorted(ALL), names)

    def test_job_requests_need_the_header_and_an_allowed_command(self):
        self.assertEqual(403, self.call("/api/jobs", b'{"command": "test"}', header=False)[0])
        self.assertEqual(400, self.call("/api/jobs", b'{"command": "record"}')[0])
        self.assertEqual(400, self.call("/api/jobs", b"not json")[0])
        self.assertEqual(400, self.call("/api/jobs", b"[1, 2]")[0])
        self.assertEqual(404, self.call("/api/run", b"{}")[0])

    def test_a_run_job_is_the_command_line_run(self):
        status, _, body = self.call("/api/jobs", b'{"command": "run", "scenario": "s1_normal"}')
        job = json.loads(body)
        self.assertEqual((200, 0), (status, job["exit"]), job)
        self.assertTrue(job["command"].startswith("python -m fleet run scenarios/s1_normal.toml --quiet --out "))
        self.assertIn("12/12 tasks done", job["output"])
        self.assertIn("사후 검증 통과", job["output"])
        made = Path(self.tmp.name) / "s1_normal"
        from fleet.run import sha256
        self.assertEqual(result("s1_normal").hashes, {f: sha256(made / f) for f in result("s1_normal").hashes})
        self.assertEqual(200, self.call("/api/run/s1_normal")[0])


class ExportTest(unittest.TestCase):
    """4. One run in one HTML file: no server, no external resource, the same data."""

    def test_the_file_holds_the_page_and_both_views(self):
        store = shared_store()
        with tempfile.TemporaryDirectory() as tmp:
            path = export_html(store, "s5_concurrent", Path(tmp) / "console.html")
            page = path.read_text(encoding="utf-8")
        self.assertNotRegex(page, r"""(src|href)\s*=\s*["']?(https?:|//|static/)""")
        self.assertNotRegex(page, r"@import|url\(")
        match = re.search(r'<script type="application/json" id="fleet-data">(.*?)</script>', page, re.S)
        self.assertIsNotNone(match)
        self.assertNotIn("</", match.group(1))
        data = json.loads(match.group(1))
        self.assertEqual(store.operations("s5_concurrent"), data["operations"])
        self.assertEqual(store.audit("s5_concurrent"), data["audit"])

    def test_the_script_cannot_end_the_page_early(self):
        self.assertNotIn("</script", (STATIC / "app.js").read_text(encoding="utf-8").lower())


class UnreadableRunTest(unittest.TestCase):
    """A run the console cannot read gets an answer with the reason, never a dropped connection
    (the browser then shows only "Failed to fetch"), and the other runs still list and open."""

    @classmethod
    def setUpClass(cls):
        shared_store()
        cls.tmp = tempfile.TemporaryDirectory()
        runs, good = Path(cls.tmp.name), result("s1_normal").out_dir
        lines = (good / "events.jsonl").read_text(encoding="utf-8").splitlines()
        older = [json.dumps({k: v for k, v in json.loads(line).items() if k != "rule"}, ensure_ascii=False) for line in lines]
        written = {"s1_normal": "\n".join(lines) + "\n",
                   "older_version": "\n".join(older) + "\n",  # a log from before ACTION rows carried their rule
                   "still_writing": "\n".join(lines[:40]) + "\n" + lines[40][:25]}  # a run stopped mid-line
        for name, text in written.items():
            (runs / name).mkdir()
            (runs / name / "events.jsonl").write_text(text, encoding="utf-8")
            for file in ("truth.jsonl", "audit.json"):
                (runs / name / file).write_bytes((good / file).read_bytes())
        cls.server = ConsoleServer(("127.0.0.1", 0), RunStore(runs, SCENARIOS))
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.tmp.cleanup()

    def get(self, path):
        try:
            with urllib.request.urlopen(self.server.url.rstrip("/") + path, timeout=60) as response:
                return response.status, response.headers.get("Content-Type"), json.loads(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code, exc.headers.get("Content-Type"), json.loads(exc.read())

    def test_the_reason_comes_back_as_json(self):
        for name, error in (("older_version", "KeyError"), ("still_writing", "JSONDecodeError")):
            status, kind, body = self.get(f"/api/run/{name}")
            self.assertEqual((500, "application/json; charset=utf-8"), (status, kind), name)
            self.assertIn(error, body["error"])
            self.assertIn("다시", body["error"])

    def test_the_list_marks_it_and_the_rest_still_open(self):
        status, _, body = self.get("/api/runs")
        entries = {e["name"]: e for e in body["entries"]}
        self.assertEqual(200, status)
        self.assertIn("JSONDecodeError", entries["still_writing"]["unreadable"])
        self.assertEqual((12, 12), (entries["older_version"]["done"], entries["s1_normal"]["done"]))
        self.get("/api/run/older_version")
        status, _, body = self.get("/api/run/s1_normal")
        self.assertEqual((200, "s1_normal"), (status, body["name"]))


if __name__ == "__main__":
    unittest.main()
