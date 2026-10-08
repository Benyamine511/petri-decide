"""Vérification formelle par exploration exhaustive de l'espace d'états.

L'exploration utilise **exactement** les fonctions du moteur
(:func:`~petri_decide.net.engine.next_step`, :func:`~petri_decide.net.engine.route_options`)
en énumérant toutes les issues que le monde extérieur peut produire :

* tout label d'un point de décision, son repli et sa transition ``error`` ;
* succès, chaque issue typée et ``on_failure`` de chaque exécutant ;
* approbation ou rejet de chaque revue humaine.

Propriétés prouvées pour **tous** les runs possibles, quel que soit le comportement
du routeur, des modèles et des humains :

* **absence de blocage** : tout run s'arrête dans un état final propre (un seul
  jeton terminal, aucun jeton orphelin hors places de budget) ;
* **terminaison** : aucun cycle infini possible ;
* **conservation des budgets** : ``pool + used`` constant ;
* **bornes** : nombre maximal de tirs (≤ ``max_fires``) et d'appels d'exécutant
  (≤ ``max_calls`` du réseau si déclaré), calculés comme plus longs chemins.

Hors preuve (signalé en avertissement) : un exécutant **sans** ``on_failure`` dont
l'échec interrompt le run par une ``RunError``.
"""

from __future__ import annotations

import itertools
from collections import deque
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass

from ..net.engine import Step, consume, next_step, produce, route_options
from ..net.model import Kind, Net
from .report import (
    BUDGET,
    DEADLOCK,
    MAX_CALLS,
    MAX_FIRES,
    NON_TERMINATION,
    STATE_LIMIT,
    STORE_CONFLICT,
    VerificationReport,
    Violation,
)

Key = tuple[int, ...]
Edge = tuple[Key, tuple[str, ...], int, int]  # (successeur, transitions tirées, tirs, appels)

DEFAULT_STATE_LIMIT = 200_000
_MAX_DEADLOCK_REPORTS = 3


def verify_net(net: Net, *, state_limit: int = DEFAULT_STATE_LIMIT) -> VerificationReport:
    """Explore tous les marquages atteignables et renvoie le rapport de preuve.

    Args:
        net: réseau à vérifier (avec ses points de décision).
        state_limit: nombre maximal d'états explorés ; au-delà, violation ``state_limit``.

    Example:
        >>> from petri_decide import example_config, load_config, verify_net
        >>> report = verify_net(load_config(example_config()).net)
        >>> report.ok, report.states, sorted(report.final_states)
        (True, 15, ['deployed', 'rejected'])
    """
    places = net.places

    def key(marking: Mapping[str, int]) -> Key:
        return tuple(marking.get(p, 0) for p in places)

    def marking_of(state: Key) -> dict[str, int]:
        return dict(zip(places, state, strict=True))

    def witness(state: Key) -> tuple[str, ...]:
        path: list[tuple[str, ...]] = []
        current: Key | None = state
        while current is not None:
            previous, names = parent[current]
            path.append(names)
            current = previous
        return tuple(name for names in reversed(path) for name in names)

    start = key(net.initial_marking())
    parent: dict[Key, tuple[Key | None, tuple[str, ...]]] = {start: (None, ())}
    edges: dict[Key, list[Edge]] = {}
    queue: deque[Key] = deque([start])
    violations: list[Violation] = []
    fired: set[str] = set()
    finals: set[str] = set()
    deadlocks = 0
    totals = {b: net.initial[b.pool] + net.initial[b.used] for b in net.budgets}
    broken_budgets: set[str] = set()
    store_conflicts: set[str] = set()

    while queue:
        state = queue.popleft()
        marking = marking_of(state)

        for budget, total in totals.items():
            if (
                budget.pool not in broken_budgets
                and marking[budget.pool] + marking[budget.used] != total
            ):
                broken_budgets.add(budget.pool)
                violations.append(
                    Violation(BUDGET, f"{budget.pool} + {budget.used} ≠ {total}", witness(state))
                )

        step = next_step(net, marking)
        if step is None:
            edges[state] = []
            final = net.final_state(marking)
            if net.is_final(marking) and final is not None:
                finals.add(final)
            elif deadlocks < _MAX_DEADLOCK_REPORTS:
                deadlocks += 1
                left = {p: n for p, n in marking.items() if n and p not in net.resources}
                violations.append(
                    Violation(DEADLOCK, f"run bloqué, jetons restants : {left}", witness(state))
                )
            continue

        if step.site is None and len(step.batch) > 1:
            by_store: dict[str, list[str]] = {}
            for member in step.batch:
                if member.store:
                    by_store.setdefault(member.store, []).append(member.name)
            for store, writers in by_store.items():
                if len(writers) > 1 and store not in store_conflicts:
                    store_conflicts.add(store)
                    violations.append(
                        Violation(
                            STORE_CONFLICT,
                            f"{' et '.join(writers)} écrivent la même clé store {store!r} dans "
                            "un même lot parallèle : la valeur gardée dépendrait de l'ordre "
                            "du lot ; utilisez des clés distinctes",
                            witness(state),
                        )
                    )

        # Énumération paresseuse : un lot de k exécutants avec on_failure a 2^k issues ;
        # state_limit est contrôlé à chaque successeur, avant d'énumérer la suite.
        successors: list[Edge] = []
        for edge in _successors(net, step, marking, key):
            successors.append(edge)
            successor, names, _, _ = edge
            fired.update(names)
            if successor not in parent:
                parent[successor] = (state, names)
                queue.append(successor)
            if len(parent) > state_limit or len(successors) > state_limit:
                violations.append(
                    Violation(
                        STATE_LIMIT,
                        f"plus de {state_limit} états : réseau trop grand ou non borné"
                        + (
                            f" (un lot de {len(step.batch)} transitions a trop de combinaisons "
                            "d'issues)"
                            if step.site is None and len(step.batch) > 1
                            else ""
                        ),
                    )
                )
                return VerificationReport(len(parent), tuple(violations), (), (), None, None)
        edges[state] = successors

    cycle = _find_cycle(start, edges)
    fires_bound = calls_bound = None
    if cycle is not None:
        entry, names = cycle
        violations.append(
            Violation(NON_TERMINATION, "un cycle permet un run infini", witness(entry) + names)
        )
    else:
        fires_bound, calls_bound = _longest_paths(start, edges)
        if fires_bound > net.max_fires:
            violations.append(
                Violation(MAX_FIRES, f"jusqu'à {fires_bound} tirs > max_fires = {net.max_fires}")
            )
        if net.max_calls is not None and calls_bound > net.max_calls:
            violations.append(
                Violation(MAX_CALLS, f"jusqu'à {calls_bound} appels > max_calls = {net.max_calls}")
            )

    warnings = [
        f"transition jamais tirable : {name}" for name in net.transitions if name not in fired
    ]
    warnings += [
        f"place terminale jamais atteinte : {place}"
        for place in places
        if place in net.terminal and place not in finals
    ]
    warnings += [
        f"{t.name} n'a pas de on_failure : un échec de son exécutant arrêtera le run "
        "(RunError, hors preuve)"
        for t in net.transitions.values()
        if t.kind is Kind.EXECUTE and t.on_failure is None
    ]
    warnings += [
        f"point {site.name!r} sans transition error : une entrée malformée (vide, caractères "
        "de contrôle, trop longue, champ absent) arrêtera le run (MalformedInput, hors preuve)"
        for site in net.sites
        if site.error is None
    ]
    ordered_finals = tuple(p for p in places if p in finals)
    return VerificationReport(
        states=len(parent),
        violations=tuple(violations),
        warnings=tuple(warnings),
        final_states=ordered_finals,
        max_fires_bound=fires_bound,
        max_calls_bound=calls_bound,
    )


@dataclass
class _Frame:
    state: Key
    via: tuple[str, ...]  # transitions tirées pour arriver dans cet état
    index: int = 0


def _successors(
    net: Net, step: Step, marking: Mapping[str, int], key: Callable[[Mapping[str, int]], Key]
) -> Iterator[Edge]:
    """Successeurs d'un pas, produits un à un (jamais la liste complète d'avance)."""
    if step.site is not None:
        for transition in route_options(net, step.site, marking):
            after = produce(consume(marking, transition.pre), transition.post)
            yield (key(after), (transition.name,), 1, 0)
        return
    consumed = dict(marking)
    for representative in step.batch:
        consumed = consume(consumed, representative.pre)
    calls = sum(t.max_calls for t in step.batch if t.kind is Kind.EXECUTE)
    for combination in itertools.product(*(t.alternatives() for t in step.batch)):
        after = consumed
        for name in combination:
            after = produce(after, net.transitions[name].post)
        yield (key(after), combination, len(step.batch), calls)


def _find_cycle(start: Key, edges: Mapping[Key, list[Edge]]) -> tuple[Key, tuple[str, ...]] | None:
    """Premier arc retour trouvé (DFS itérative) : état d'entrée du cycle et transitions du cycle.

    La pile représente toujours le chemin courant depuis l'état initial, ce qui
    permet de reconstruire le cycle dès qu'un arc revient sur un état « en cours ».
    """
    in_progress, done = 1, 2
    color: dict[Key, int] = {start: in_progress}
    stack = [_Frame(start, ())]
    while stack:
        frame = stack[-1]
        outgoing = edges.get(frame.state, [])
        if frame.index >= len(outgoing):
            color[frame.state] = done
            stack.pop()
            continue
        successor, names, _, _ = outgoing[frame.index]
        frame.index += 1
        status = color.get(successor)
        if status == in_progress:
            position = next(i for i, f in enumerate(stack) if f.state == successor)
            loop = [name for f in stack[position + 1 :] for name in f.via]
            return successor, (*loop, *names)
        if status is None:
            color[successor] = in_progress
            stack.append(_Frame(successor, names))
    return None


def _longest_paths(start: Key, edges: Mapping[Key, list[Edge]]) -> tuple[int, int]:
    """Plus longs chemins (tirs, appels) dans le graphe acyclique, en ordre topologique inverse."""
    order: list[Key] = []
    seen: set[Key] = {start}
    stack: list[tuple[Key, int]] = [(start, 0)]
    while stack:
        state, index = stack.pop()
        outgoing = edges.get(state, [])
        if index < len(outgoing):
            stack.append((state, index + 1))
            successor = outgoing[index][0]
            if successor not in seen:
                seen.add(successor)
                stack.append((successor, 0))
        else:
            order.append(state)  # post-ordre : successeurs déjà traités
    fires: dict[Key, int] = {}
    calls: dict[Key, int] = {}
    for state in order:
        outgoing = edges.get(state, [])
        fires[state] = max((f + fires[s] for s, _, f, _ in outgoing), default=0)
        calls[state] = max((c + calls[s] for s, _, _, c in outgoing), default=0)
    return fires[start], calls[start]
