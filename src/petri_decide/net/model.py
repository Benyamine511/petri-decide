"""Petri net model: places, typed transitions and markings.

The net is **immutable** once built: the same object serves the execution engine and
the formal verifier, which guarantees that what is proven is exactly what is executed.

A *marking* maps each place to a number of tokens. It is represented by a dense
``dict[str, int]`` (all places are present).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType

__all__ = [
    "SELECTABLE",
    "BudgetPair",
    "DecisionSite",
    "Kind",
    "Marking",
    "Net",
    "Transition",
    "has_tokens",
]

Marking = dict[str, int]


class Kind(StrEnum):
    """Role of a transition, deduced from the configuration."""

    PLAIN = "plain"
    """Ordinary transition, chosen by priority then declaration order."""
    ROUTE = "route"
    """Chosen by the decision gate of a routing point."""
    EXECUTE = "execute"
    """Calls an executor; its alternatives cover the other outcomes."""
    ALTERNATIVE = "alternative"
    """Outcome of an executor (``on_failure`` or ``outcomes``); never chosen alone."""
    APPROVE = "approve"
    """Human review, "approved" outcome; stands for the approve/reject pair."""
    REJECT = "reject"
    """Human review, "rejected" outcome; never chosen alone."""


# Transitions the engine can choose by itself (the others are outcomes).
SELECTABLE = frozenset({Kind.PLAIN, Kind.EXECUTE, Kind.APPROVE})


def has_tokens(marking: Mapping[str, int], pre: Mapping[str, int]) -> bool:
    """True if ``marking`` holds at least the tokens required by ``pre``.

    Single enabling rule, shared by :meth:`Net.enabled`, the engine (building of the
    parallel batches) and the exploration.
    """
    return all(marking.get(p, 0) >= w for p, w in pre.items())


@dataclass(frozen=True)
class Transition:
    """A transition of the net.

    ``pre`` and ``post`` give the tokens consumed and produced per place. The other
    fields only make sense for some roles (see :class:`Kind`).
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
    require_output: bool = False
    """Executor transitions: an empty output (``None``, blank text, empty container) is a
    failure, which takes ``on_failure`` (0.7.0)."""
    output_policy: str | None = None
    """Executor transitions: policy of the output guard for this transition (0.7.0)."""
    output_schema: str | None = None
    """Executor transitions: ``module:Name`` validating the output (0.7.0)."""

    def alternatives(self) -> tuple[str, ...]:
        """Transitions actually fireable when this transition is chosen.

        For an executor: success, typed outcomes (``outcomes``) then ``on_failure``. For a
        human review: approval then rejection. Otherwise: itself.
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
    """Conservative budget: ``pool + used`` stays constant (proven by ``verify``)."""

    pool: str
    used: str


@dataclass(frozen=True)
class DecisionSite:
    """Minimal view of a decision point, enough for the engine and the proof."""

    name: str
    source: str
    routes: tuple[str, ...]
    fallback: str
    error: str | None = None


class Net:
    """Immutable Petri net, shared by the engine and the verifier.

    Args:
        places: place identifiers.
        transitions: transitions of the net; the order breaks priority ties.
        initial: initial marking ``{place: tokens}``.
        terminal: final places (never consumed).
        budgets: ``(pool, used)`` pairs whose sum is conserved.
        sites: decision points seen by the engine and the proof.
        max_fires: maximal number of firings of a run (guard proven by ``verify``).
        max_calls: bound on the model calls of a run (``None``: none).
        parallel: fire the independent executors of the same step together.
        success: success places and, for each, the transitions that confirm it (0.7.0):
            ``verify`` proves that the place is reached only after one of them fired, with
            no executor failure since.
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
        success: Mapping[str, Iterable[str]] | None = None,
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
        self.success: Mapping[str, frozenset[str]] = MappingProxyType(
            {place: frozenset(confirmers) for place, confirmers in (success or {}).items()}
        )
        # Resource places: excluded from the "no orphan token" check at the end of a run.
        self.resources: frozenset[str] = frozenset(
            p for b in self.budgets for p in (b.pool, b.used)
        )
        # Candidates sorted once and for all: decreasing priority then declaration.
        self.selectable: tuple[Transition, ...] = tuple(
            sorted(
                (t for t in self.transitions.values() if t.kind in SELECTABLE),
                key=lambda t: (-t.priority, t.order),
            )
        )

    def initial_marking(self) -> Marking:
        """Modifiable copy of the initial marking."""
        return dict(self.initial)

    def enabled(self, marking: Mapping[str, int], transition: Transition) -> bool:
        """True if the marking holds enough tokens to fire ``transition``."""
        return has_tokens(marking, transition.pre)

    def is_final(self, marking: Mapping[str, int]) -> bool:
        """Clean end: a single terminal token and no token outside resources."""
        terminal_tokens = sum(marking.get(p, 0) for p in self.terminal)
        stray = any(
            marking.get(p, 0) > 0
            for p in self.places
            if p not in self.terminal and p not in self.resources
        )
        return terminal_tokens == 1 and not stray

    def final_state(self, marking: Mapping[str, int]) -> str | None:
        """Name of the marked terminal place, or ``None``."""
        for place in self.places:
            if place in self.terminal and marking.get(place, 0) > 0:
                return place
        return None
