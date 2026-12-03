"""Task catalog: the DexBench taxonomy, the skill registry, and task definitions.

Shared, read-only data. Both the orchestrator and the executor read it; neither
writes it at run time.
"""

from .binding import BoundStep, UnboundPlaceholder, expand_predicates, expand_steps, render_instruction
from .loader import DEFAULT_ROOT, CatalogError, load_catalog
from .model import Action, Catalog, Predicate, SensorType, Skill, Step, Task
from .validate import Issue, validate

__all__ = [
    "DEFAULT_ROOT",
    "Action",
    "BoundStep",
    "Catalog",
    "CatalogError",
    "Issue",
    "Predicate",
    "SensorType",
    "Skill",
    "Step",
    "Task",
    "UnboundPlaceholder",
    "expand_predicates",
    "expand_steps",
    "load_catalog",
    "render_instruction",
    "validate",
]
