"""DexBench orchestrator: one upper system running four humanoids across DexBench domains.

Packages and the rule between them:

    fleet.catalog       task and skill definitions (shared, read-only)
    fleet.orchestrator  the upper system; judges from robot responses and observations only
    fleet.sim           the virtual executor; owns the hidden world state and fault injection
    fleet.audit         after a run, scores orchestrator verdicts against the hidden state

fleet.orchestrator never imports fleet.sim or fleet.audit (tests/test_boundaries.py).
"""

__version__ = "0.1.0"
