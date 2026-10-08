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

from .model import SELECTABLE, DecisionSite, Kind, Marking, Net, Transition, has_tokens


@dataclass(frozen=True)
class Step:
    """Pas à jouer : soit une décision (``site``), soit un lot de transitions."""

    site: DecisionSite | None = None
    batch: tuple[Transition, ...] = ()


def consume(marking: Mapping[str, int], pre: Mapping[str, int]) -> Marking:
    """Retire les jetons de ``pre``. Lève ``ValueError`` si un compteur deviendrait négatif.

    Args:
        marking: marquage courant.
        pre: jetons à retirer ``{place: poids}``.
    """
    result = dict(marking)
    for place, weight in pre.items():
        result[place] = result.get(place, 0) - weight
        if result[place] < 0:
            raise ValueError(f"jetons insuffisants dans {place!r}")
    return result


def produce(marking: Mapping[str, int], post: Mapping[str, int]) -> Marking:
    """Ajoute les jetons de ``post``.

    Args:
        marking: marquage courant.
        post: jetons à ajouter ``{place: poids}``.
    """
    result = dict(marking)
    for place, weight in post.items():
        result[place] = result.get(place, 0) + weight
    return result


def next_step(net: Net, marking: Mapping[str, int]) -> Step | None:
    """Pas suivant pour ce marquage, ou ``None`` si le run est terminé.

    Args:
        net: réseau.
        marking: marquage courant.
    """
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
            if other.kind is Kind.EXECUTE and independent and has_tokens(remaining, other.pre):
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

    Args:
        net: réseau.
        site: point de décision qui décide.
        marking: marquage courant.
    """
    names = [n for n in site.routes if net.enabled(marking, net.transitions[n])]
    names.append(site.fallback)
    if site.error:
        names.append(site.error)
    return tuple(net.transitions[n] for n in dict.fromkeys(names))


def certain_store_conflicts(net: Net) -> list[str]:
    """Conflits ``store`` *certains*, détectables sans explorer le réseau.

    Deux exécutants A et B (réseau parallèle) écrivant la même clé ``store`` finissent
    forcément dans le même lot quand :

    * leurs entrées sont disjointes et **exclusives** (aucune autre transition
      choisissable ou de routage ne consomme ces places : personne ne peut leur voler
      un jeton, donc une fois franchissables elles le restent) ;
    * et une même transition T produit d'un coup les entrées des deux (ou le marquage
      initial les contient déjà).

    Dès que T est tirée, A et B sont franchissables ensemble et le premier lot
    d'exécutants les contient tous les deux (``next_step``). Les cas qui dépendent du
    déroulement (routage, ordre des tirs) restent l'affaire de ``verify``.
    """
    if not net.parallel:
        return []
    members = sorted(_exclusive_store_writers(net).values(), key=lambda t: t.order)
    feeders: list[tuple[str | None, Mapping[str, int]]] = [(None, net.initial)]
    feeders += [(t.name, t.post) for t in net.transitions.values()]
    found: list[str] = []
    for i, a in enumerate(members):
        for b in members[i + 1 :]:
            if a.store != b.store or not set(a.pre).isdisjoint(b.pre):
                continue
            needs = {**a.pre, **b.pre}
            feeder = next((f for f in feeders if has_tokens(f[1], needs)), None)
            if feeder is not None:
                found.append(_store_conflict_message(a, b, feeder[0]))
    return found


def _exclusive_store_writers(net: Net) -> dict[str, Transition]:
    """Executors with a ``store`` whose input places no other transition can consume."""
    choosers: dict[str, set[str]] = {}
    for t in net.transitions.values():
        if t.kind in SELECTABLE or t.kind is Kind.ROUTE:
            for place in t.pre:
                choosers.setdefault(place, set()).add(t.name)
    return {
        t.name: t
        for t in net.selectable
        if t.kind is Kind.EXECUTE
        and t.store
        and t.pre
        and all(choosers.get(p) == {t.name} for p in t.pre)
    }


def _store_conflict_message(a: Transition, b: Transition, feeder: str | None) -> str:
    when = "dès le départ" if feeder is None else f"dès que {feeder} est tirée"
    return (
        f"{a.name} et {b.name} écrivent la même clé store {a.store!r} et "
        f"seront exécutées dans le même lot parallèle {when} : la valeur "
        "gardée dépendrait de l'ordre du lot ; utilisez des clés distinctes "
        "(ou net.parallel: false)"
    )
