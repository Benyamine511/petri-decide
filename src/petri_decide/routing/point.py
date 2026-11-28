"""Decision point: where, on what and how routing is decided."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field as dc_field
from types import MappingProxyType
from typing import Any

from ..net.model import DecisionSite
from .conformal import ConformalCalibration
from .labels import LabelSpec

__all__ = [
    "DEFAULT_MAX_CHARS",
    "FALLBACK",
    "GLINER_MAX_CHARS",
    "Constraint",
    "DecisionPoint",
    "Example",
    "routes_automatically",
]

FALLBACK = "fallback"

DEFAULT_MAX_CHARS = 20_000
"""Default ``max_chars`` of a point (abuse guard)."""
GLINER_MAX_CHARS = 2_000
"""Default ``max_chars`` of a GLiNER point loaded from a configuration (0.5.0), and the
value above which ``verify`` warns: the model reads the whole text, so a long input is
slow (13.6 s measured at ~2,500 tokens) and can change the decision."""
"""``expect`` value of an example that must go to the fallback."""


def routes_automatically(probability: float, threshold: float) -> bool:
    """Single threshold rule, shared by the gate and :func:`sweep_tau`.

    A zero probability never routes automatically, even with ``tau = 0``: without any
    information, the declaration order would designate an arbitrary label.
    """
    return probability > 0.0 and probability >= threshold


@dataclass(frozen=True)
class Constraint:
    """If the ``when`` flag is raised, the ``forbid`` labels cannot come out.

    Their probability is moved to ``redirect`` (a label) before the choice; without
    ``redirect`` it is simply removed.
    """

    when: str
    forbid: tuple[str, ...]
    redirect: str | None = None


@dataclass(frozen=True)
class Example:
    """Control example: ``verify`` checks that ``text`` goes to ``expect``.

    ``expect`` is a label name or ``"fallback"``. With ``router.few_shot: true``, the
    examples are also sent to a GLiNER2 router as *few-shot* examples.
    """

    text: str
    expect: str


@dataclass(frozen=True)
class DecisionPoint:
    """Complete configuration of a decision point."""

    name: str
    source: str
    labels: tuple[LabelSpec, ...]
    fallback: str
    error: str | None = None
    field: str | None = None
    """Key of ``task.data`` read by the router; ``None`` = the request text."""
    tau: float = 0.75
    instruction: str = ""
    detectors: tuple[str, ...] = ("pii",)
    constraints: tuple[Constraint, ...] = ()
    router: Mapping[str, Any] = dc_field(
        default_factory=lambda: MappingProxyType({"type": "keyword"})
    )
    examples: tuple[Example, ...] = ()
    whitespace_is_corruption: bool = False
    max_chars: int = DEFAULT_MAX_CHARS
    conformal: ConformalCalibration | None = None
    temperature: float = 1.0
    """Opt-in (0.5.0): ``T`` applied to the router probabilities, see :mod:`.adjust`."""
    bias: Mapping[str, float] = dc_field(default_factory=lambda: MappingProxyType({}))
    """Opt-in (0.5.0): per-label offsets ``{label: b}``, see :mod:`.adjust`; empty = none."""

    @property
    def label_names(self) -> tuple[str, ...]:
        """Label names, in declaration order."""
        return tuple(label.name for label in self.labels)

    def label(self, name: str) -> LabelSpec:
        """Label by its name (``KeyError`` if it does not exist)."""
        for label in self.labels:
            if label.name == name:
                return label
        raise KeyError(name)

    def threshold(self, name: str, point_tau: float | None = None) -> float:
        """Threshold applied to the label ``name``.

        Its own ``tau`` if it has one, otherwise ``point_tau`` (sweep) or, failing that,
        the point's ``tau``.
        """
        own = self.label(name).tau
        if own is not None:
            return own
        return self.tau if point_tau is None else point_tau

    def long_input_warning(self) -> str | None:
        """Warning when a GLiNER point accepts inputs longer than :data:`GLINER_MAX_CHARS`."""
        kind = self.router.get("type")
        if kind not in ("gliner", "gliner-onnx") or self.max_chars <= GLINER_MAX_CHARS:
            return None
        return (
            f"point {self.name!r}: max_chars {self.max_chars} on a {kind} router; the model "
            f"reads the whole text (slow and less accurate on long inputs): keep it at "
            f"{GLINER_MAX_CHARS} or less, and extract the request from long documents first"
        )

    def site(self) -> DecisionSite:
        """View used by the engine and the proof."""
        return DecisionSite(
            name=self.name,
            source=self.source,
            routes=tuple(dict.fromkeys(label.transition for label in self.labels)),
            fallback=self.fallback,
            error=self.error,
        )
