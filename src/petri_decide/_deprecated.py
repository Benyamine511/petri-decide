"""Names removed from a module in 0.6.0, still importable with a warning (internal).

Second round of 0.6.0 (RevueCode RC-N4): the split of ``orchestrator`` and
``config.loader`` (m10) had removed 11 constants that 0.5.0 re-exported there. They are
served again by a module ``__getattr__`` that emits a ``DeprecationWarning`` naming the
module to import them from.
"""

from __future__ import annotations

import importlib
import warnings
from collections.abc import Callable, Mapping
from typing import Any

__all__ = ["LOADER_MOVED", "ORCHESTRATOR_MOVED", "moved"]

_EVENTS = "petri_decide.audit.events"
_POINT = "petri_decide.routing.point"
ORCHESTRATOR_MOVED: Mapping[str, str] = {
    "BUILTIN_DETECTORS": "petri_decide.routing.detectors",
    "DEFAULT_REVIEWER": "petri_decide.human.policies",
    "EXECUTION_FAILED": _EVENTS,
    "EXECUTION_STARTED": _EVENTS,
    "FIRED": _EVENTS,
    "HOOK_FAILED": _EVENTS,
    "HUMAN_REVIEW": _EVENTS,
}
LOADER_MOVED: Mapping[str, str] = {
    "DEFAULT_MAX_CHARS": _POINT,
    "DEFAULT_REVIEWER": "petri_decide.human.policies",
    "FALLBACK": _POINT,
    "GLINER_MAX_CHARS": _POINT,
}


def moved(module: str, names: Mapping[str, str]) -> Callable[[str], Any]:
    """Module ``__getattr__`` serving ``names`` (``{name: new module}``) with a warning."""

    def get_moved(name: str) -> Any:
        target = names.get(name)
        if target is None:
            raise AttributeError(f"module {module!r} has no attribute {name!r}")
        warnings.warn(
            f"{module}.{name} is deprecated (moved in 0.6.0): import it from {target}",
            DeprecationWarning,
            stacklevel=2,
        )
        return getattr(importlib.import_module(target), name)

    return get_moved
