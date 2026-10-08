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
    return _Explorer(net, state_limit).run()


class _StateLimitReached(Exception):
    """Raised inside the exploration when ``state_limit`` is exceeded."""


class _Explorer:
    """Breadth-first exploration of the reachable markings of one net."""

    def __init__(self, net: Net, state_limit: int) -> None:
        self.net = net
        self.state_limit = state_limit
        self.places = net.places
        self.start = self.key(net.initial_marking())
        self.parent: dict[Key, tuple[Key | None, tuple[str, ...]]] = {self.start: (None, ())}
        self.edges: dict[Key, list[Edge]] = {}
        self.queue: deque[Key] = deque([self.start])
        self.violations: list[Violation] = []
        self.fired: set[str] = set()
        self.finals: set[str] = set()
        self.deadlocks = 0
        self.totals = {b: net.initial[b.pool] + net.initial[b.used] for b in net.budgets}
        self.broken_budgets: set[str] = set()
        self.store_conflicts: set[str] = set()

    def key(self, marking: Mapping[str, int]) -> Key:
        return tuple(marking.get(p, 0) for p in self.places)

    def marking_of(self, state: Key) -> dict[str, int]:
        return dict(zip(self.places, state, strict=True))

    def witness(self, state: Key) -> tuple[str, ...]:
        path: list[tuple[str, ...]] = []
        current: Key | None = state
        while current is not None:
            previous, names = self.parent[current]
            path.append(names)
            current = previous
        return tuple(name for names in reversed(path) for name in names)

    def run(self) -> VerificationReport:
        while self.queue:
            state = self.queue.popleft()
            try:
                self._visit(state)
            except _StateLimitReached:
                return VerificationReport(
                    len(self.parent), tuple(self.violations), (), (), None, None
                )
        fires_bound, calls_bound = self._check_bounds()
        return VerificationReport(
            states=len(self.parent),
            violations=tuple(self.violations),
            warnings=tuple(self._warnings()),
            final_states=tuple(p for p in self.places if p in self.finals),
            max_fires_bound=fires_bound,
            max_calls_bound=calls_bound,
        )

    def _visit(self, state: Key) -> None:
        marking = self.marking_of(state)
        self._check_budgets(state, marking)
        step = next_step(self.net, marking)
        if step is None:
            self.edges[state] = []
            self._check_end(state, marking)
            return
        if step.site is None and len(step.batch) > 1:
            self._check_batch_stores(state, step)
        self._expand(state, step, marking)

    def _check_budgets(self, state: Key, marking: Mapping[str, int]) -> None:
        for budget, total in self.totals.items():
            if (
                budget.pool not in self.broken_budgets
                and marking[budget.pool] + marking[budget.used] != total
            ):
                self.broken_budgets.add(budget.pool)
                self.violations.append(
                    Violation(
                        BUDGET, f"{budget.pool} + {budget.used} ≠ {total}", self.witness(state)
                    )
                )

    def _check_end(self, state: Key, marking: Mapping[str, int]) -> None:
        """A state without any step: a clean final state, or a deadlock."""
        final = self.net.final_state(marking)
        if self.net.is_final(marking) and final is not None:
            self.finals.add(final)
        elif self.deadlocks < _MAX_DEADLOCK_REPORTS:
            self.deadlocks += 1
            left = {p: n for p, n in marking.items() if n and p not in self.net.resources}
            self.violations.append(
                Violation(DEADLOCK, f"run bloqué, jetons restants : {left}", self.witness(state))
            )

    def _check_batch_stores(self, state: Key, step: Step) -> None:
        by_store: dict[str, list[str]] = {}
        for member in step.batch:
            if member.store:
                by_store.setdefault(member.store, []).append(member.name)
        for store, writers in by_store.items():
            if len(writers) > 1 and store not in self.store_conflicts:
                self.store_conflicts.add(store)
                self.violations.append(
                    Violation(
                        STORE_CONFLICT,
                        f"{' et '.join(writers)} écrivent la même clé store {store!r} dans "
                        "un même lot parallèle : la valeur gardée dépendrait de l'ordre "
                        "du lot ; utilisez des clés distinctes",
                        self.witness(state),
                    )
                )

    def _expand(self, state: Key, step: Step, marking: Mapping[str, int]) -> None:
        # Lazy enumeration: a batch of k executors with on_failure has 2^k outcomes;
        # state_limit is checked at each successor, before enumerating the rest.
        successors: list[Edge] = []
        for edge in _successors(self.net, step, marking, self.key):
            successors.append(edge)
            successor, names, _, _ = edge
            self.fired.update(names)
            if successor not in self.parent:
                self.parent[successor] = (state, names)
                self.queue.append(successor)
            if len(self.parent) > self.state_limit or len(successors) > self.state_limit:
                self._report_state_limit(step)
                raise _StateLimitReached
        self.edges[state] = successors

    def _report_state_limit(self, step: Step) -> None:
        batch = step.site is None and len(step.batch) > 1
        self.violations.append(
            Violation(
                STATE_LIMIT,
                f"plus de {self.state_limit} états : réseau trop grand ou non borné"
                + (
                    f" (un lot de {len(step.batch)} transitions a trop de combinaisons d'issues)"
                    if batch
                    else ""
                ),
            )
        )

    def _check_bounds(self) -> tuple[int | None, int | None]:
        """Termination (no cycle), then the longest paths against max_fires / max_calls."""
        net = self.net
        cycle = _find_cycle(self.start, self.edges)
        if cycle is not None:
            entry, names = cycle
            self.violations.append(
                Violation(
                    NON_TERMINATION, "un cycle permet un run infini", self.witness(entry) + names
                )
            )
            return None, None
        fires_bound, calls_bound = _longest_paths(self.start, self.edges)
        if fires_bound > net.max_fires:
            self.violations.append(
                Violation(MAX_FIRES, f"jusqu'à {fires_bound} tirs > max_fires = {net.max_fires}")
            )
        if net.max_calls is not None and calls_bound > net.max_calls:
            self.violations.append(
                Violation(MAX_CALLS, f"jusqu'à {calls_bound} appels > max_calls = {net.max_calls}")
            )
        return fires_bound, calls_bound

    def _warnings(self) -> list[str]:
        return self._coverage_warnings() + self._proof_gap_warnings()

    def _coverage_warnings(self) -> list[str]:
        """Transitions never fired and terminal places never reached."""
        net = self.net
        warnings = [
            f"transition jamais tirable : {name}"
            for name in net.transitions
            if name not in self.fired
        ]
        warnings += [
            f"place terminale jamais atteinte : {place}"
            for place in self.places
            if place in net.terminal and place not in self.finals
        ]
        return warnings

    def _proof_gap_warnings(self) -> list[str]:
        """Failures that stop a run outside the proof (no on_failure, no error transition)."""
        net = self.net
        warnings = [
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
        return warnings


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
