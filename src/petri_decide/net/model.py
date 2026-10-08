"""Modèle du réseau de Petri : places, transitions typées et marquages.

Le réseau est **immuable** une fois construit : le même objet sert au moteur
d'exécution et au vérificateur formel, ce qui garantit que l'on prouve
exactement ce que l'on exécute.

Un *marquage* associe à chaque place un nombre de jetons. Il est représenté par un
``dict[str, int]`` dense (toutes les places sont présentes).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType

Marking = dict[str, int]


class Kind(StrEnum):
    """Rôle d'une transition, déduit de la configuration."""

    PLAIN = "plain"
    """Transition ordinaire, choisie par priorité puis ordre de déclaration."""
    ROUTE = "route"
    """Choisie par la porte de décision d'un point de routage."""
    EXECUTE = "execute"
    """Appelle un exécutant ; ses alternatives couvrent les autres issues."""
    ALTERNATIVE = "alternative"
    """Issue d'un exécutant (``on_failure`` ou ``outcomes``) ; jamais choisie seule."""
    APPROVE = "approve"
    """Revue humaine, issue « approuvé » ; représente la paire approbation/rejet."""
    REJECT = "reject"
    """Revue humaine, issue « rejeté » ; jamais choisie seule."""


# Transitions que le moteur peut choisir d'elles-mêmes (les autres sont des issues).
SELECTABLE = frozenset({Kind.PLAIN, Kind.EXECUTE, Kind.APPROVE})


def has_tokens(marking: Mapping[str, int], pre: Mapping[str, int]) -> bool:
    """Vrai si ``marking`` contient au moins les jetons demandés par ``pre``.

    Règle unique de franchissabilité, partagée par :meth:`Net.enabled`, le moteur
    (constitution des lots parallèles) et l'exploration.
    """
    return all(marking.get(p, 0) >= w for p, w in pre.items())


@dataclass(frozen=True)
class Transition:
    """Une transition du réseau.

    ``pre`` et ``post`` donnent les jetons consommés et produits par place.
    Les autres champs n'ont de sens que pour certains rôles (voir :class:`Kind`).
    """

    name: str
    pre: Mapping[str, int]
    post: Mapping[str, int]
    kind: Kind = Kind.PLAIN
    order: int = 0
    priority: int = 0
    executor: str | None = None
    on_failure: str | None = None
    outcomes: Mapping[str, str] = field(default_factory=dict)
    reviewer: str | None = None
    reject: str | None = None
    hook: str | None = None
    max_calls: int = 0
    store: str | None = None

    def alternatives(self) -> tuple[str, ...]:
        """Transitions effectivement tirables quand cette transition est choisie.

        Pour un exécutant : succès, issues typées (``outcomes``) puis ``on_failure``.
        Pour une revue humaine : approbation puis rejet. Sinon : elle-même.
        """
        if self.kind is Kind.EXECUTE:
            names = [self.name, *self.outcomes.values()]
            if self.on_failure:
                names.append(self.on_failure)
            return tuple(dict.fromkeys(names))
        if self.kind is Kind.APPROVE and self.reject:
            return (self.name, self.reject)
        return (self.name,)


@dataclass(frozen=True)
class BudgetPair:
    """Budget conservatif : ``pool + used`` reste constant (prouvé par ``verify``)."""

    pool: str
    used: str


@dataclass(frozen=True)
class DecisionSite:
    """Vue minimale d'un point de décision, suffisante pour le moteur et la preuve."""

    name: str
    source: str
    routes: tuple[str, ...]
    fallback: str
    error: str | None = None


class Net:
    """Réseau de Petri immuable, partagé par le moteur et le vérificateur.

    Args:
        places: identifiants des places.
        transitions: transitions du réseau ; l'ordre départage les égalités de priorité.
        initial: marquage initial ``{place: jetons}``.
        terminal: places finales (jamais consommées).
        budgets: paires ``(pool, used)`` dont la somme est conservée.
        sites: points de décision vus par le moteur et la preuve.
        max_fires: nombre maximal de tirs d'un run (garde-fou prouvé par ``verify``).
        max_calls: borne sur les appels de modèle d'un run (``None`` : aucune).
        parallel: tire ensemble les exécutants indépendants d'un même pas.
    """

    def __init__(
        self,
        *,
        places: Iterable[str],
        transitions: Iterable[Transition],
        initial: Mapping[str, int],
        terminal: Iterable[str],
        budgets: Iterable[BudgetPair] = (),
        sites: Iterable[DecisionSite] = (),
        max_fires: int = 30,
        max_calls: int | None = None,
        parallel: bool = True,
    ) -> None:
        self.places: tuple[str, ...] = tuple(places)
        self.transitions: Mapping[str, Transition] = MappingProxyType(
            {t.name: t for t in transitions}
        )
        self.initial: Mapping[str, int] = MappingProxyType(
            {p: int(initial.get(p, 0)) for p in self.places}
        )
        self.terminal: frozenset[str] = frozenset(terminal)
        self.budgets: tuple[BudgetPair, ...] = tuple(budgets)
        self.sites: tuple[DecisionSite, ...] = tuple(sites)
        self.max_fires = max_fires
        self.max_calls = max_calls
        self.parallel = parallel
        # Places de ressources : exclues du contrôle « aucun jeton orphelin » en fin de run.
        self.resources: frozenset[str] = frozenset(
            p for b in self.budgets for p in (b.pool, b.used)
        )
        # Candidates triées une fois pour toutes : priorité décroissante puis déclaration.
        self.selectable: tuple[Transition, ...] = tuple(
            sorted(
                (t for t in self.transitions.values() if t.kind in SELECTABLE),
                key=lambda t: (-t.priority, t.order),
            )
        )

    def initial_marking(self) -> Marking:
        """Copie modifiable du marquage initial."""
        return dict(self.initial)

    def enabled(self, marking: Mapping[str, int], transition: Transition) -> bool:
        """Vrai si le marquage contient assez de jetons pour tirer ``transition``."""
        return has_tokens(marking, transition.pre)

    def is_final(self, marking: Mapping[str, int]) -> bool:
        """Fin propre : un seul jeton terminal et aucun jeton hors ressources."""
        terminal_tokens = sum(marking.get(p, 0) for p in self.terminal)
        stray = any(
            marking.get(p, 0) > 0
            for p in self.places
            if p not in self.terminal and p not in self.resources
        )
        return terminal_tokens == 1 and not stray

    def final_state(self, marking: Mapping[str, int]) -> str | None:
        """Nom de la place terminale marquée, ou ``None``."""
        for place in self.places:
            if place in self.terminal and marking.get(place, 0) > 0:
                return place
        return None
