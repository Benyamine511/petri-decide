"""Formal verification by exhaustive exploration of the state space.

The exploration uses **exactly** the engine's functions
(:func:`~petri_decide.net.engine.next_step`, :func:`~petri_decide.net.engine.route_options`)
while enumerating every outcome the outside world can produce:

* every label of a decision point, its fallback and its ``error`` transition;
* success, each typed outcome and ``on_failure`` of each executor;
* approval or rejection of each human review.

Properties proven for **all** possible runs, whatever the behavior of the router, the
models and the humans:

* **no deadlock**: every run stops in a clean final state (a single terminal token, no
  orphan token outside budget places);
* **termination**: no infinite cycle is possible;
* **budget conservation**: ``pool + used`` constant;
* **bounds**: maximal number of firings (≤ ``max_fires``) and of executor calls
  (≤ the net's ``max_calls`` if declared), computed as longest paths.
* **confirmed success** (0.7.0, ``net.success``): a success place is reached only after
  one of its confirming transitions fired, with no executor failure (``on_failure``)
  since. A human approval, a route or a plain transition does not confirm: a review
  cannot turn a failure into a success. The exploration then also tracks, per state,
  which success places are confirmed (the state count grows accordingly).

Outside the proof (reported as a warning): an executor **without** ``on_failure`` whose
failure stops the run with a ``RunError``.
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
    SUCCESS_UNCONFIRMED,
    VerificationReport,
    Violation,
)

__all__ = [
    "DEFAULT_STATE_LIMIT",
    "Edge",
    "Key",
    "verify_net",
]

Key = tuple[int, ...]
Edge = tuple[Key, tuple[str, ...], int, int]  # (successor, fired transitions, firings, calls)

DEFAULT_STATE_LIMIT = 200_000
_MAX_DEADLOCK_REPORTS = 3


def verify_net(net: Net, *, state_limit: int = DEFAULT_STATE_LIMIT) -> VerificationReport:
    """Explore every reachable marking and return the proof report.

    Args:
        net: net to verify (with its decision points).
        state_limit: maximal number of explored states; beyond, ``state_limit`` violation.

    Example:
        >>> from petri_decide import example_config, load_config, verify_net
        >>> report = verify_net(load_config(example_config()).net)
        >>> report.ok, report.states, sorted(report.final_states)
        (True, 19, ['deployed', 'failed', 'pending_review', 'rejected'])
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
        # Confirmed success (0.7.0): one bit per success place, appended to the state key.
        self.success = sorted(net.success.items())
        self.failures = frozenset(t.on_failure for t in net.transitions.values() if t.on_failure)
        self.unconfirmed: set[str] = set()
        self.start = self.key(net.initial_marking(), 0)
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

    def key(self, marking: Mapping[str, int], confirmed: int = 0) -> Key:
        tokens = tuple(marking.get(p, 0) for p in self.places)
        return (*tokens, confirmed) if self.success else tokens

    def marking_of(self, state: Key) -> dict[str, int]:
        return dict(zip(self.places, state[: len(self.places)], strict=True))

    def confirmed_after(self, confirmed: int, fired: tuple[str, ...]) -> int:
        """Success places confirmed after ``fired``: a failure clears them all."""
        if any(name in self.failures for name in fired):
            return 0
        for bit, (_, confirmers) in enumerate(self.success):
            if any(name in confirmers for name in fired):
                confirmed |= 1 << bit
        return confirmed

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
            success_states=tuple(place for place, _ in self.success),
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
            self._check_success(state, final)
        elif self.deadlocks < _MAX_DEADLOCK_REPORTS:
            self.deadlocks += 1
            left = {p: n for p, n in marking.items() if n and p not in self.net.resources}
            self.violations.append(
                Violation(DEADLOCK, f"run stuck, tokens left: {left}", self.witness(state))
            )

    def _check_success(self, state: Key, final: str) -> None:
        """A success place reached without a confirming execution since the last failure."""
        for bit, (place, confirmers) in enumerate(self.success):
            if place != final or state[-1] >> bit & 1 or place in self.unconfirmed:
                continue
            self.unconfirmed.add(place)
            self.violations.append(
                Violation(
                    SUCCESS_UNCONFIRMED,
                    f"success state {place!r} reached without a successful confirming "
                    f"execution after the last failure (confirming: {sorted(confirmers)}); a "
                    "human approval does not confirm a success",
                    self.witness(state),
                )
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
                        f"{' and '.join(writers)} write the same store key {store!r} in "
                        "the same parallel batch: the kept value would depend on the "
                        "batch order; use distinct keys",
                        self.witness(state),
                    )
                )

    def _expand(self, state: Key, step: Step, marking: Mapping[str, int]) -> None:
        # Lazy enumeration: a batch of k executors with on_failure has 2^k outcomes;
        # state_limit is checked at each successor, before enumerating the rest.
        successors: list[Edge] = []
        confirmed = state[-1] if self.success else 0

        def key(after: Mapping[str, int], fired: tuple[str, ...]) -> Key:
            return self.key(after, self.confirmed_after(confirmed, fired))

        for edge in _successors(self.net, step, marking, key):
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
                f"more than {self.state_limit} states: net too large or unbounded"
                + (
                    f" (a batch of {len(step.batch)} transitions has too many outcome combinations)"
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
                    NON_TERMINATION, "a cycle allows an infinite run", self.witness(entry) + names
                )
            )
            return None, None
        fires_bound, calls_bound = _longest_paths(self.start, self.edges)
        if fires_bound > net.max_fires:
            self.violations.append(
                Violation(MAX_FIRES, f"up to {fires_bound} firings > max_fires = {net.max_fires}")
            )
        if net.max_calls is not None and calls_bound > net.max_calls:
            self.violations.append(
                Violation(MAX_CALLS, f"up to {calls_bound} calls > max_calls = {net.max_calls}")
            )
        return fires_bound, calls_bound

    def _warnings(self) -> list[str]:
        return self._coverage_warnings() + self._proof_gap_warnings()

    def _coverage_warnings(self) -> list[str]:
        """Transitions never fired and terminal places never reached."""
        net = self.net
        warnings = [
            f"transition never fireable: {name}"
            for name in net.transitions
            if name not in self.fired
        ]
        warnings += [
            f"terminal place never reached: {place}"
            for place in self.places
            if place in net.terminal and place not in self.finals
        ]
        return warnings

    def _proof_gap_warnings(self) -> list[str]:
        """Failures that stop a run outside the proof (no on_failure, no error transition)."""
        net = self.net
        warnings = [
            f"{t.name} has no on_failure: a failure of its executor will stop the run "
            "(RunError, outside the proof)"
            for t in net.transitions.values()
            if t.kind is Kind.EXECUTE and t.on_failure is None
        ]
        warnings += [
            f"point {site.name!r} without an error transition: a malformed input (empty, "
            "control characters, too long, missing field) will stop the run (MalformedInput, "
            "outside the proof)"
            for site in net.sites
            if site.error is None
        ]
        return warnings


@dataclass
class _Frame:
    state: Key
    via: tuple[str, ...]  # transitions fired to reach this state
    index: int = 0


def _successors(
    net: Net,
    step: Step,
    marking: Mapping[str, int],
    key: Callable[[Mapping[str, int], tuple[str, ...]], Key],
) -> Iterator[Edge]:
    """Successors of a step, produced one by one (never the full list in advance)."""
    if step.site is not None:
        for transition in route_options(net, step.site, marking):
            after = produce(consume(marking, transition.pre), transition.post)
            yield (key(after, (transition.name,)), (transition.name,), 1, 0)
        return
    consumed = dict(marking)
    for representative in step.batch:
        consumed = consume(consumed, representative.pre)
    calls = sum(t.max_calls for t in step.batch if t.kind is Kind.EXECUTE)
    for combination in itertools.product(*(t.alternatives() for t in step.batch)):
        after = consumed
        for name in combination:
            after = produce(after, net.transitions[name].post)
        yield (key(after, combination), combination, len(step.batch), calls)


def _find_cycle(start: Key, edges: Mapping[Key, list[Edge]]) -> tuple[Key, tuple[str, ...]] | None:
    """First back edge found (iterative DFS): entry state of the cycle and its transitions.

    The stack always holds the current path from the initial state, which allows the
    cycle to be rebuilt as soon as an edge goes back to a state "in progress".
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
    """Longest paths (firings, calls) in the acyclic graph, in reverse topological order."""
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
            order.append(state)  # post-order: successors already processed
    fires: dict[Key, int] = {}
    calls: dict[Key, int] = {}
    for state in order:
        outgoing = edges.get(state, [])
        fires[state] = max((f + fires[s] for s, _, f, _ in outgoing), default=0)
        calls[state] = max((c + calls[s] for s, _, _, c in outgoing), default=0)
    return fires[start], calls[start]
