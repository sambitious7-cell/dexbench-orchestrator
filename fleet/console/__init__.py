"""Read-only web console (docs/stage-7.md): the four robots on one virtual time axis.

    data.py    what the screens show, read from runs/<scenario>/: the orchestrator's
               events.jsonl for the operations view; audit.json and the executor's
               truth.jsonl only for the audit view, after the run
    jobs.py    the buttons: the existing commands (run, run-all, unittest) and nothing else
    server.py  http.server on 127.0.0.1: three static files and a small JSON API
    export.py  one self-contained HTML file per run, opened without a server
    static/    index.html, app.css, app.js; no external resources

"Read-only" means the console never changes the judgement logic, the task definitions or the
recorded hashes, and never re-judges anything: it shows the logs as written.
"""
