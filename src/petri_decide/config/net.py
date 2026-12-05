"""``net`` section: places, budgets, transitions and their roles."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from ..errors import ConfigError
from ..human.policies import DEFAULT_REVIEWER
from ..net.model import BudgetPair, Kind, Transition
from ..routing.point import DecisionPoint
from .guard import transition_output_keys
from .primitives import _bool, _hook, _int, _keys, _mapping, _name, _sequence, _weights

__all__ = [
    "_NET_KEYS",
    "_TRANSITION_KEYS",
    "_RawTransition",
    "_classify",
    "_parse_budgets",
    "_parse_places",
    "_parse_success",
    "_parse_terminal",
    "_parse_transitions",
]

_NET_KEYS = {
    "places",
    "initial",
    "terminal",
    "budgets",
    "max_fires",
    "max_calls",
    "parallel",
    "transitions",
    "success",
}
_TRANSITION_KEYS = {
    "pre",
    "post",
    "executor",
    "on_failure",
    "outcomes",
    "human",
    "reviewer",
    "priority",
    "hook",
    "max_calls",
    "store",
    "require_output",
    "output_policy",
    "output_schema",
}


@dataclass
class _RawTransition:
    name: str
    order: int
    spec: Mapping[str, Any]
    pre: dict[str, int]
    post: dict[str, int]


def _parse_transitions(net: Mapping[str, Any], places: set[str]) -> list[_RawTransition]:
    where = "net.transitions"
    specs = _mapping(net.get("transitions"), where)
    if not specs:
        raise ConfigError(f"{where}: at least one transition is required")
    raws: list[_RawTransition] = []
    for order, (name, raw_spec) in enumerate(specs.items()):
        at = f"{where}.{_name(name, where)}"
        spec = _mapping(raw_spec, at)
        _keys(spec, _TRANSITION_KEYS, at)
        pre = _weights(spec.get("pre"), f"{at}.pre", places)
        if not pre:
            raise ConfigError(f"{at}.pre: at least one input place is required")
        post = _weights(spec.get("post", {}), f"{at}.post", places)
        raws.append(_RawTransition(name, order, spec, pre, post))
    return raws


_HumanGroups = dict[tuple[tuple[tuple[str, int], ...], str], dict[str, list[str]]]


def _classify(raws: list[_RawTransition], points: list[DecisionPoint]) -> list[Transition]:
    """Deduce the role of each transition and check the structural rules."""
    by_name = {raw.name: raw for raw in raws}
    route_owner = _route_owners(points, by_name)
    alternative_owner = _alternative_owners(raws, by_name)
    human_groups: _HumanGroups = defaultdict(lambda: {"approve": [], "reject": []})
    transitions = [
        _build_transition(raw, raw.name in route_owner, raw.name in alternative_owner, human_groups)
        for raw in raws
    ]
    partners = _pair_reviews(human_groups)
    return [
        Transition(**{**t.__dict__, "reject": partners[t.name]}) if t.kind is Kind.APPROVE else t
        for t in transitions
    ]


def _route_owners(
    points: list[DecisionPoint], by_name: Mapping[str, _RawTransition]
) -> dict[str, str]:
    """Route, fallback and error transitions of each point: ``{transition: point}``."""
    where = "net.transitions"
    route_owner: dict[str, str] = {}
    for point in points:
        site = point.site()
        for name in (*site.routes, site.fallback, *([site.error] if site.error else [])):
            owner = route_owner.setdefault(name, point.name)
            if owner != point.name:
                raise ConfigError(f"{where}.{name}: used by two points ({owner}, {point.name})")
            if by_name[name].pre.get(point.source) != 1:
                raise ConfigError(f"{where}.{name}.pre: must consume 1 token from {point.source!r}")
        for backup in (point.fallback, point.error):
            if backup is not None and by_name[backup].pre != {point.source: 1}:
                raise ConfigError(
                    f"{where}.{backup}.pre: a fallback must be exactly {{{point.source}: 1}}"
                )
    return route_owner


def _executor_targets(raw: _RawTransition) -> list[tuple[str, str]]:
    """``(key, target)`` of the ``on_failure`` and ``outcomes`` of an executor transition."""
    where = f"net.transitions.{raw.name}"
    spec = raw.spec
    targets: list[tuple[str, str]] = []
    if spec.get("on_failure") is not None:
        targets.append(("on_failure", _name(spec["on_failure"], f"{where}.on_failure")))
    for outcome, target in _mapping(spec.get("outcomes", {}), f"{where}.outcomes").items():
        _name(outcome, f"{where}.outcomes")
        targets.append((f"outcomes.{outcome}", _name(target, f"{where}.outcomes.{outcome}")))
    return targets


def _alternative_owners(
    raws: list[_RawTransition], by_name: Mapping[str, _RawTransition]
) -> dict[str, str]:
    """Alternative outcomes of executors: ``{alternative transition: executor transition}``."""
    where = "net.transitions"
    alternative_owner: dict[str, str] = {}
    for raw in raws:
        if "executor" not in raw.spec:
            for key in (
                "on_failure",
                "outcomes",
                "max_calls",
                "store",
                "require_output",
                "output_policy",
                "output_schema",
            ):
                if key in raw.spec:
                    raise ConfigError(
                        f"{where}.{raw.name}.{key}: reserved for transitions with executor"
                    )
            continue
        for key, target in _executor_targets(raw):
            at = f"{where}.{raw.name}.{key}"
            if target not in by_name:
                raise ConfigError(f"{at}: unknown transition {target!r}")
            if target == raw.name:
                raise ConfigError(f"{at}: a transition cannot be its own outcome")
            if by_name[target].pre != raw.pre:
                raise ConfigError(f"{at}: {target!r} must have the same pre as {raw.name!r}")
            owner = alternative_owner.setdefault(target, raw.name)
            if owner != raw.name:
                raise ConfigError(f"{at}: {target!r} is already the outcome of {owner!r}")
    return alternative_owner


def _check_role(at: str, spec: Mapping[str, Any], is_route: bool, is_alternative: bool) -> None:
    human = spec.get("human")
    if is_route and is_alternative:
        raise ConfigError(f"{at}: cannot be both a route and an executor outcome")
    if (is_route or is_alternative) and ("executor" in spec or human is not None):
        raise ConfigError(f"{at}: a route or an outcome cannot have executor or human")
    if "executor" in spec and human is not None:
        raise ConfigError(f"{at}: executor and human are mutually exclusive")
    if "reviewer" in spec and human is None:
        raise ConfigError(f"{at}.reviewer: reserved for human transitions")


def _build_transition(
    raw: _RawTransition, is_route: bool, is_alternative: bool, human_groups: _HumanGroups
) -> Transition:
    spec = raw.spec
    at = f"net.transitions.{raw.name}"
    _check_role(at, spec, is_route, is_alternative)
    common: dict[str, Any] = {
        "name": raw.name,
        "pre": MappingProxyType(raw.pre),
        "post": MappingProxyType(raw.post),
        "order": raw.order,
        "priority": _int(spec.get("priority", 0), f"{at}.priority"),
        "hook": _hook(spec.get("hook"), f"{at}.hook"),
    }
    if is_route:
        return Transition(kind=Kind.ROUTE, **common)
    if is_alternative:
        return Transition(kind=Kind.ALTERNATIVE, **common)
    if "executor" in spec:
        return Transition(
            kind=Kind.EXECUTE,
            executor=_name(spec["executor"], f"{at}.executor"),
            on_failure=spec.get("on_failure"),
            outcomes=MappingProxyType(dict(spec.get("outcomes", {}))),
            max_calls=_int(spec.get("max_calls", 1), f"{at}.max_calls", 0),
            store=_name(spec["store"], f"{at}.store") if "store" in spec else None,
            require_output=_bool(spec.get("require_output", False), f"{at}.require_output"),
            **transition_output_keys(spec, at),
            **common,
        )
    human = spec.get("human")
    if human is None:
        return Transition(kind=Kind.PLAIN, **common)
    if human not in ("approve", "reject"):
        raise ConfigError(f"{at}.human: 'approve' or 'reject' expected")
    reviewer = _name(spec.get("reviewer", DEFAULT_REVIEWER), f"{at}.reviewer")
    human_groups[(tuple(sorted(raw.pre.items())), reviewer)][human].append(raw.name)
    kind = Kind.APPROVE if human == "approve" else Kind.REJECT
    return Transition(kind=kind, reviewer=reviewer, **common)


def _pair_reviews(human_groups: _HumanGroups) -> dict[str, str]:
    """Exactly one approve and one reject per (pre, reviewer): ``{approve: reject}``."""
    partners: dict[str, str] = {}
    for (pre, reviewer), group in human_groups.items():
        if len(group["approve"]) != 1 or len(group["reject"]) != 1:
            names = group["approve"] + group["reject"]
            raise ConfigError(
                f"net.transitions: human review {names} (reviewer {reviewer!r}, pre "
                f"{dict(pre)}): exactly one approve and one reject transition with the "
                "same pre are needed"
            )
        partners[group["approve"][0]] = group["reject"][0]
    return partners


def _parse_places(net_spec: Mapping[str, Any]) -> list[str]:
    places_list = [_name(p, "net.places") for p in _sequence(net_spec.get("places"), "net.places")]
    if not places_list:
        raise ConfigError("net.places: at least one place is required")
    if len(set(places_list)) != len(places_list):
        raise ConfigError("net.places: duplicate place")
    return places_list


def _parse_terminal(net_spec: Mapping[str, Any], places: set[str]) -> list[str]:
    terminal = [
        _name(p, "net.terminal") for p in _sequence(net_spec.get("terminal"), "net.terminal")
    ]
    if not terminal:
        raise ConfigError("net.terminal: at least one terminal place is required")
    unknown_terminal = sorted(set(terminal) - places)
    if unknown_terminal:
        raise ConfigError(f"net.terminal: unknown place(s) {unknown_terminal}")
    return terminal


def _parse_budgets(net_spec: Mapping[str, Any], places: set[str]) -> list[BudgetPair]:
    budgets: list[BudgetPair] = []
    for i, raw_budget in enumerate(_sequence(net_spec.get("budgets", []), "net.budgets")):
        at = f"net.budgets[{i}]"
        budget = _mapping(raw_budget, at)
        _keys(budget, {"pool", "used"}, at)
        pool, used = (
            _name(budget.get("pool"), f"{at}.pool"),
            _name(budget.get("used"), f"{at}.used"),
        )
        if pool not in places or used not in places or pool == used:
            raise ConfigError(f"{at}: pool and used must be two distinct existing places")
        budgets.append(BudgetPair(pool, used))
    return budgets


def _parse_success(
    net_spec: Mapping[str, Any], terminal: list[str], transitions: list[Transition]
) -> dict[str, frozenset[str]]:
    """``net.success`` (0.7.0): ``{success place: transitions that confirm it}``.

    A list confirms each place with any successful execution; a mapping names, for each
    place, the executions or business outcomes (``outcomes``) that confirm it. A human
    approval or an ``on_failure`` alternative never confirms.
    """
    raw = net_spec.get("success")
    if raw is None:
        return {}
    by_name = {t.name: t for t in transitions}
    failures = {t.on_failure for t in transitions if t.on_failure}
    outcomes = frozenset({target for t in transitions for target in t.outcomes.values()} - failures)
    executions = frozenset(t.name for t in transitions if t.kind is Kind.EXECUTE)
    if isinstance(raw, (list, tuple)):
        spec: dict[str, Any] = {_name(p, "net.success"): None for p in raw}
    elif isinstance(raw, Mapping):
        spec = dict(raw)
    else:
        raise ConfigError("net.success: a list or a mapping of terminal places is expected")
    success: dict[str, frozenset[str]] = {}
    for place, confirmers in spec.items():
        at = f"net.success.{place}"
        if place not in net_spec.get("places", ()):
            raise ConfigError(f"{at}: unknown place")
        if place not in terminal:
            raise ConfigError(f"{at}: not a terminal place")
        if confirmers is None:
            success[place] = executions
        else:
            success[place] = _confirmers(at, confirmers, set(by_name), executions | outcomes)
    return success


def _confirmers(at: str, raw: Any, known: set[str], allowed: frozenset[str]) -> frozenset[str]:
    """Confirming transitions of a success place: executions or business outcomes."""
    names = [_name(n, at) for n in _sequence(raw, at)]
    for name in names:
        if name not in known:
            raise ConfigError(f"{at}: unknown transition {name!r}")
        if name not in allowed:
            raise ConfigError(
                f"{at}: {name!r} must be an execution or a business outcome (outcomes) of "
                "an executor; a human approval or an on_failure transition never "
                "confirms a success"
            )
    return frozenset(names)
