"""Labels de routage et contrat des routeurs.

Un routeur ne décide rien : il renvoie une probabilité par label. C'est la porte
(:class:`~petri_decide.routing.gate.DecisionGate`) qui applique validation,
contraintes, seuil et repli. N'importe quel objet qui respecte :class:`Router`
peut donc être branché (GLiNER, scikit-learn, règles métier, LLM...).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable


@dataclass(frozen=True)
class LabelSpec:
    """Un label de décision.

    Attributs :
        name: identifiant du label (lu tel quel par GLiNER2).
        transition: transition tirée quand ce label est choisi.
        description: description en langage naturel ; c'est elle qui guide un
            classifieur zéro-shot comme GLiNER2, sans entraînement.
        keywords: mots-clés du routeur ``keyword`` (préfixes, insensibles à la casse).
        tau: seuil propre à ce label ; ``None`` = seuil du point de décision.
    """

    name: str
    transition: str
    description: str = ""
    keywords: tuple[str, ...] = ()
    tau: float | None = None


@runtime_checkable
class Router(Protocol):
    """Contrat d'un routeur.

    ``probabilities`` doit renvoyer une probabilité dans [0, 1] pour **chaque** label,
    sans label supplémentaire, avec une somme ≤ 1. Tout écart lève
    :class:`~petri_decide.errors.ContractViolation` dans la porte.
    """

    def probabilities(
        self, text: str, labels: Sequence[LabelSpec], instruction: str
    ) -> Mapping[str, float]:
        """Probabilité de chaque label pour ``text``."""
        ...


def describe_component(component: object) -> dict[str, Any]:
    """Description traçable d'un composant (routeur, exécutant), sans secret.

    Utilise ``component.describe()`` s'il existe, sinon le nom de la classe.
    """
    describe = getattr(component, "describe", None)
    if callable(describe):
        described = describe()
        if isinstance(described, dict):
            return described
    return {"type": type(component).__name__}
