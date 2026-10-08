"""Sémantique d'un pas d'exécution.

Ces fonctions sont **les seules** à décider de ce qui se passe à chaque pas. Le
moteur (:mod:`petri_decide.orchestrator`) les appelle avec des issues concrètes ;
le vérificateur (:mod:`petri_decide.verify`) les appelle en énumérant toutes les
issues possibles. Ce partage est ce qui rend la preuve fidèle à l'exécution.

Règle d'un pas, à partir d'un marquage :

1. Si la place source d'un point de décision est marquée, ce point décide
   (points pris dans l'ordre de déclaration).
2. Sinon, la transition choisissable de plus haute priorité (puis la première
   déclarée) est tirée. Si c'est un exécutant et que ``parallel`` est actif, les
   autres exécutants franchissables **indépendants** (aucune place d'entrée
   commune) sont tirés dans le même lot, en parallèle.
3. Si rien n'est franchissable, le run est terminé.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from .model import DecisionSite, Kind, Marking, Net, Transition


@dataclass(frozen=True)
class Step:
    """Pas à jouer : soit une décision (``site``), soit un lot de transitions."""

    site: DecisionSite | None = None
    batch: tuple[Transition, ...] = ()


def consume(marking: Mapping[str, int], pre: Mapping[str, int]) -> Marking:
    """Retire les jetons de ``pre``. Lève ``ValueError`` si un compteur deviendrait négatif."""
    result = dict(marking)
    for place, weight in pre.items():
        result[place] = result.get(place, 0) - weight
        if result[place] < 0:
            raise ValueError(f"jetons insuffisants dans {place!r}")
    return result


def produce(marking: Mapping[str, int], post: Mapping[str, int]) -> Marking:
    """Ajoute les jetons de ``post``."""
    result = dict(marking)
    for place, weight in post.items():
        result[place] = result.get(place, 0) + weight
    return result


def _has_tokens(marking: Mapping[str, int], pre: Mapping[str, int]) -> bool:
    return all(marking.get(p, 0) >= w for p, w in pre.items())


def next_step(net: Net, marking: Mapping[str, int]) -> Step | None:
    """Pas suivant pour ce marquage, ou ``None`` si le run est terminé."""
    for site in net.sites:
        if marking.get(site.source, 0) > 0:
            return Step(site=site)

    candidates = [t for t in net.selectable if net.enabled(marking, t)]
    if not candidates:
        return None

    first = candidates[0]
    batch = [first]
    if net.parallel and first.kind is Kind.EXECUTE:
        remaining = consume(marking, first.pre)
        inputs = set(first.pre)
        for other in candidates[1:]:
            independent = inputs.isdisjoint(other.pre)
            if other.kind is Kind.EXECUTE and independent and _has_tokens(remaining, other.pre):
                batch.append(other)
                remaining = consume(remaining, other.pre)
                inputs.update(other.pre)
    return Step(batch=tuple(batch))


def route_options(
    net: Net, site: DecisionSite, marking: Mapping[str, int]
) -> tuple[Transition, ...]:
    """Transitions qu'une décision peut effectivement tirer depuis ce marquage.

    Un label dont la transition n'est pas franchissable (budget épuisé, par exemple)
    retombe sur ``fallback`` : il n'apparaît donc pas ici. ``fallback`` et ``error``
    ne consomment que la source (règle validée au chargement) et sont toujours
    franchissables quand le point décide.
    """
    names = [n for n in site.routes if net.enabled(marking, net.transitions[n])]
    names.append(site.fallback)
    if site.error:
        names.append(site.error)
    return tuple(net.transitions[n] for n in dict.fromkeys(names))
