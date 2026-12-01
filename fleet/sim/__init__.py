"""The virtual executor.

Simulates four humanoids, keeps the hidden world state, and injects scenario
faults (link drops, occlusion, failed grasps). The orchestrator reaches it only
through protocol messages. It never imports fleet.orchestrator.
"""
