"""Point de décision : où, sur quoi et comment le routage est décidé."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field as dc_field
from types import MappingProxyType
from typing import Any

from ..net.model import DecisionSite
from .conformal import ConformalCalibration
from .labels import LabelSpec

FALLBACK = "fallback"
"""Valeur ``expect`` d'un exemple qui doit partir au repli."""


@dataclass(frozen=True)
class Constraint:
    """Si le drapeau ``when`` est levé, les labels ``forbid`` ne peuvent pas sortir.

    Leur probabilité est transférée sur ``redirect`` (un label) avant le choix ;
    sans ``redirect`` elle est simplement retirée.
    """

    when: str
    forbid: tuple[str, ...]
    redirect: str | None = None


@dataclass(frozen=True)
class Example:
    """Exemple de contrôle : ``verify`` vérifie que ``text`` part sur ``expect``.

    ``expect`` est un nom de label ou ``"fallback"``. Les exemples servent aussi de
    *few-shot* au routeur GLiNER2.
    """

    text: str
    expect: str


@dataclass(frozen=True)
class DecisionPoint:
    """Configuration complète d'un point de décision."""

    name: str
    source: str
    labels: tuple[LabelSpec, ...]
    fallback: str
    error: str | None = None
    field: str | None = None
    """Clé de ``task.data`` lue par le routeur ; ``None`` = le texte de la demande."""
    tau: float = 0.75
    instruction: str = ""
    detectors: tuple[str, ...] = ("pii",)
    constraints: tuple[Constraint, ...] = ()
    router: Mapping[str, Any] = dc_field(
        default_factory=lambda: MappingProxyType({"type": "keyword"})
    )
    examples: tuple[Example, ...] = ()
    whitespace_is_corruption: bool = False
    max_chars: int = 20_000
    conformal: ConformalCalibration | None = None

    @property
    def label_names(self) -> tuple[str, ...]:
        """Noms des labels, dans l'ordre de déclaration."""
        return tuple(label.name for label in self.labels)

    def label(self, name: str) -> LabelSpec:
        """Label par son nom (``KeyError`` s'il n'existe pas)."""
        for label in self.labels:
            if label.name == name:
                return label
        raise KeyError(name)

    def site(self) -> DecisionSite:
        """Vue utilisée par le moteur et la preuve."""
        return DecisionSite(
            name=self.name,
            source=self.source,
            routes=tuple(dict.fromkeys(label.transition for label in self.labels)),
            fallback=self.fallback,
            error=self.error,
        )
