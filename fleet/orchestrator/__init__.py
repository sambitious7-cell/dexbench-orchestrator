"""The upper system.

Plans tasks from the catalog, runs one execution loop per robot, and judges each
step from what the robot reports and what sensors observe. It never imports
fleet.sim or fleet.audit, so it cannot read the executor's hidden state or know
which scenario is running. tests/test_boundaries.py enforces this.
"""
