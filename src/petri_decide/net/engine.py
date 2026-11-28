"""Semantics of one execution step.

These functions are **the only ones** that decide what happens at each step. The engine
(:mod:`petri_decide.orchestrator`) calls them with concrete outcomes; the verifier
(:mod:`petri_decide.verify`) calls them while enumerating every possible outcome. This
sharing is what makes the proof faithful to the execution.

Rule of a step, from a marking:

1. If the source place of a decision point is marked, that point decides (points taken
   in declaration order).
2. Otherwise, the choosable transition with the highest priority (then the first
   declared) is fired. If it is an executor and ``parallel`` is on, the other enabled
   **independent** executors (no common input place) are fired in the same batch, in
   parallel.
3. If nothing is enabled, the run is over.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from .model import SELECTABLE, DecisionSite, Kind, Marking, Net, Transition, has_tokens

__all__ = [
    "Step",
    "certain_store_conflicts",
    "consume",
    "next_step",
    "produce",
    "route_options",
]


@dataclass(frozen=True)
class Step:
    """Step to play: either a decision (``site``) or a batch of transitions."""

    site: DecisionSite | None = None
    batch: tuple[Transition, ...] = ()


def consume(marking: Mapping[str, int], pre: Mapping[str, int]) -> Marking:
    """Remove the tokens of ``pre``. Raises ``ValueError`` if a counter would go negative.

    Args:
        marking: current marking.
        pre: tokens to remove ``{place: weight}``.
    """
    result = dict(marking)
    for place, weight in pre.items():
        result[place] = result.get(place, 0) - weight
        if result[place] < 0:
            raise ValueError(f"not enough tokens in {place!r}")
    return result


def produce(marking: Mapping[str, int], post: Mapping[str, int]) -> Marking:
    """Add the tokens of ``post``.

    Args:
        marking: current marking.
        post: tokens to add ``{place: weight}``.
    """
    result = dict(marking)
    for place, weight in post.items():
        result[place] = result.get(place, 0) + weight
    return result


def next_step(net: Net, marking: Mapping[str, int]) -> Step | None:
    """Next step for this marking, or ``None`` if the run is over.

    Args:
        net: net.
        marking: current marking.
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
    """Transitions a decision can actually fire from this marking.

    A label whose transition is not enabled (exhausted budget, for example) falls back to
    ``fallback``: it therefore does not appear here. ``fallback`` and ``error`` only
    consume the source (rule validated at load time) and are always enabled when the
    point decides.

    Args:
        net: net.
        site: deciding decision point.
        marking: current marking.
    """
    names = [n for n in site.routes if net.enabled(marking, net.transitions[n])]
    names.append(site.fallback)
    if site.error:
        names.append(site.error)
    return tuple(net.transitions[n] for n in dict.fromkeys(names))


def certain_store_conflicts(net: Net) -> list[str]:
    """*Certain* ``store`` conflicts, detectable without exploring the net.

    Two executors A and B (parallel net) writing the same ``store`` key necessarily end
    up in the same batch when:

    * their inputs are disjoint and **exclusive** (no other choosable or routing
      transition consumes these places: nobody can steal a token from them, so once
      enabled they stay enabled);
    * and a single transition T produces the inputs of both at once (or the initial
      marking already contains them).

    As soon as T fires, A and B are enabled together and the first batch of executors
    contains both (``next_step``). Cases that depend on the run (routing, firing order)
    remain the job of ``verify``.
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
    when = "from the start" if feeder is None else f"as soon as {feeder} fires"
    return (
        f"{a.name} and {b.name} write the same store key {a.store!r} and "
        f"will run in the same parallel batch {when}: the kept value "
        "would depend on the batch order; use distinct keys "
        "(or net.parallel: false)"
    )
