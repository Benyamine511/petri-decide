"""Routing labels and router contract.

A router decides nothing: it returns one probability per label. The gate
(:class:`~petri_decide.routing.gate.DecisionGate`) applies validation, constraints,
threshold and fallback. Any object that respects :class:`Router` can therefore be
plugged in (GLiNER, scikit-learn, business rules, LLM...).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

__all__ = [
    "LabelSpec",
    "Router",
    "describe_component",
]


@dataclass(frozen=True)
class LabelSpec:
    """A decision label.

    Attributes:
        name: label identifier (read as is by GLiNER2).
        transition: transition fired when this label is chosen.
        description: natural-language description; it is what guides a zero-shot
            classifier such as GLiNER2, without training.
        keywords: keywords of the ``keyword`` router (prefixes, case-insensitive).
        tau: threshold of this label; ``None`` = threshold of the decision point.
    """

    name: str
    transition: str
    description: str = ""
    keywords: tuple[str, ...] = ()
    tau: float | None = None


@runtime_checkable
class Router(Protocol):
    """Contract of a router.

    ``probabilities`` must return a probability in [0, 1] for **each** label, with no
    extra label, summing to at most 1. Any deviation raises
    :class:`~petri_decide.errors.ContractViolation` in the gate.

    **Thread safety (0.6.0).** A router may declare a class attribute
    ``thread_safe = True``: the gates then call it concurrently (``run_many``, servers).
    Without it (default ``False``), every gate sharing the router object goes through
    **one lock per router instance**, so a router shared by several points is never
    called by two threads at once. The provided routers are thread-safe
    (``keyword``, ``gliner-onnx``) or serialize their model internally (``gliner``,
    ``gliner-entities``).
    """

    def probabilities(
        self, text: str, labels: Sequence[LabelSpec], instruction: str
    ) -> Mapping[str, float]:
        """Probability of each label for ``text``."""
        ...


def describe_component(component: object) -> dict[str, Any]:
    """Traceable description of a component (router, executor), without secrets.

    Uses ``component.describe()`` if it exists, otherwise the class name.
    """
    describe = getattr(component, "describe", None)
    if callable(describe):
        described = describe()
        if isinstance(described, dict):
            return described
    return {"type": type(component).__name__}
