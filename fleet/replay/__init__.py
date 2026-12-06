"""After a run: the executor's ground truth as a USD scene for Isaac Sim (docs/stage-8.md).

    usd.py       truth.jsonl -> replay.usda (1 time code = 1 tick = 0.1 s) and replay_view.usda
                 (30 time codes per second for smooth capture; USD rescales the data layer)
    layout.toml  where each place of a cell is drawn (presentation only)

Like the audit, it reads the logs only after the run and imports neither the orchestrator nor
the executor (tests/test_boundaries.py). It writes USD as text, so it needs no USD library;
tools/usd_check.py checks the result with Isaac Sim's own USD.
"""
