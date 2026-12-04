"""Vocabulary of the catalog format. The validator checks definitions against it."""

KINDS = ("manipulation", "utility")

# How a skill may be re-issued (README, "재실행 정책").
#   SAFE          harmless to run again even if it already took effect
#   VERIFY_FIRST  run again only after an observation shows the post-condition is false
#   NEVER_BLIND   cannot be undone; retry automatically only when the pre-condition
#                 is observed intact, otherwise hand over to the operator
RERUN_POLICIES = ("SAFE", "VERIFY_FIRST", "NEVER_BLIND")

# What a robot does on its own when the link to the orchestrator drops mid-skill.
# Only one behaviour is implemented (fleet/sim/robot.py): finish the running skill,
# record the result in the journal, start nothing new (docs/stage-4.md).
LINK_LOSS_POLICIES = ("FINISH_SKILL_THEN_HOLD",)

# Sensor types are defined in catalog/sensors.toml. Their data travels on one of these paths.
SENSOR_PATHS = ("cell", "robot")

PRIORITIES = (1, 2, 3)  # 1 is the most urgent

# State predicates: name -> (required fields, optional fields).
PREDICATES: dict[str, tuple[frozenset[str], frozenset[str]]] = {
    "at": (frozenset({"object", "place"}), frozenset()),
    "in_hand": (frozenset({"object"}), frozenset()),
    "hand_empty": (frozenset(), frozenset()),
    "pose_within": (frozenset({"object", "target", "tol_mm", "tol_deg"}), frozenset()),
    "stable": (frozenset({"object", "seconds"}), frozenset()),
    "measure_in_range": (frozenset({"quantity", "target"}), frozenset({"min", "max", "source"})),
    "state_is": (frozenset({"target", "state"}), frozenset()),
}

# Fields every predicate may carry. foreach is allowed only in task success conditions.
COMMON_PREDICATE_FIELDS = frozenset({"pred", "negate", "foreach"})

NUMERIC_FIELDS = frozenset({"tol_mm", "tol_deg", "seconds", "min", "max"})
NAME_FIELDS = frozenset({"object", "place", "target", "state", "quantity"})
