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


def routes_automatically(probability: float, threshold: float) -> bool:
    """Règle unique du seuil, partagée par la porte et :func:`sweep_tau`.

    Une probabilité nulle ne route jamais automatiquement, même avec ``tau = 0`` : sans
    aucune information, l'ordre de déclaration désignerait un label arbitraire.
    """
    return probability > 0.0 and probability >= threshold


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
    temperature: float = 1.0
    """Opt-in (0.5.0): ``T`` applied to the router probabilities, see :mod:`.adjust`."""
    bias: Mapping[str, float] = dc_field(default_factory=lambda: MappingProxyType({}))
    """Opt-in (0.5.0): per-label offsets ``{label: b}``, see :mod:`.adjust`; empty = none."""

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

    def threshold(self, name: str, point_tau: float | None = None) -> float:
        """Seuil appliqué au label ``name``.

        Son propre ``tau`` s'il en a un, sinon ``point_tau`` (balayage) ou, à défaut, le
        ``tau`` du point.
        """
        own = self.label(name).tau
        if own is not None:
            return own
        return self.tau if point_tau is None else point_tau

    def site(self) -> DecisionSite:
        """Vue utilisée par le moteur et la preuve."""
        return DecisionSite(
            name=self.name,
            source=self.source,
            routes=tuple(dict.fromkeys(label.transition for label in self.labels)),
            fallback=self.fallback,
            error=self.error,
        )
