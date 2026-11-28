"""Loading and validation of the declarative configuration.

Accepted formats: Python ``dict``, ``.json`` file, ``.yaml``/``.yml`` file (PyYAML, a
core dependency). Any inconsistency raises :class:`~petri_decide.errors.ConfigError`
**at load time**, with the exact path of the faulty key: a configuration that loads is
structurally consistent (the dynamic proof is done by ``verify``).

Unknown keys are refused: a typo (``on_failur``) never passes silently.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any

from ..audit.hashing import stable_hash
from ..errors import ConfigError
from ..human.policies import DEFAULT_REVIEWER
from ..net.engine import certain_store_conflicts
from ..net.model import BudgetPair, Kind, Net, Transition
from ..routing.adjust import LabelBias, check_bias, check_temperature
from ..routing.conformal import ConformalCalibration
from ..routing.gliner import check_prompt_text
from ..routing.labels import LabelSpec
from ..routing.plugins import parse_detector_spec
from ..routing.point import (
    DEFAULT_MAX_CHARS,
    FALLBACK,
    GLINER_MAX_CHARS,
    Constraint,
    DecisionPoint,
    Example,
)

__all__ = [
    "WorkflowConfig",
    "load_config",
    "read_config_file",
]

# Identifier: a letter (accented ones included) or "_", then letters, digits, "_" or "-".
_NAME = re.compile(r"^[^\W\d][\w-]*$")

_TOP_KEYS = {
    "name",
    "description",
    "version",
    "net",
    "routing",
    "executors",
    "humans",
    "human",
    "detectors",
}
_NET_KEYS = {
    "places",
    "initial",
    "terminal",
    "budgets",
    "max_fires",
    "max_calls",
    "parallel",
    "transitions",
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
}
_POINT_KEYS = {
    "name",
    "source",
    "field",
    "labels",
    "fallback",
    "error",
    "tau",
    "instruction",
    "detectors",
    "constraints",
    "router",
    "examples",
    "whitespace_is_corruption",
    "max_chars",
    "conformal",
    "temperature",
    "bias",
}
_LABEL_KEYS = {"transition", "description", "keywords", "tau"}


@dataclass(frozen=True)
class WorkflowConfig:
    """Validated configuration, ready to be instantiated by the ``Orchestrator``."""

    net: Net
    points: tuple[DecisionPoint, ...]
    executors: Mapping[str, Mapping[str, Any]]
    humans: Mapping[str, Mapping[str, Any]]
    base_dir: Path
    fingerprint: str
    raw: Mapping[str, Any]
    detectors: Mapping[str, Mapping[str, Any]] = field(default_factory=lambda: MappingProxyType({}))
    """Declared custom detectors (root key ``detectors``), imported by the orchestrator."""

    @property
    def executor_names(self) -> frozenset[str]:
        """Executors referenced by the net."""
        return frozenset(
            t.executor for t in self.net.transitions.values() if t.executor is not None
        )

    @property
    def reviewers(self) -> frozenset[str]:
        """Reviewers referenced by the human reviews."""
        return frozenset(
            t.reviewer for t in self.net.transitions.values() if t.reviewer is not None
        )

    @property
    def hooks(self) -> frozenset[str]:
        """Hooks referenced by the transitions."""
        return frozenset(t.hook for t in self.net.transitions.values() if t.hook is not None)


# -- file reading ---------------------------------------------------------------


class _DuplicateKeyError(ValueError):
    """Key present twice in the same object (the second one overwrote the first)."""


def _unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    data: dict[str, Any] = {}
    for key, value in pairs:
        if key in data:
            raise _DuplicateKeyError(
                f"duplicate key {key!r} in the same JSON object (the second would overwrite "
                "the first)"
            )
        data[key] = value
    return data


_LOADERS: dict[int, Any] = {}


def _unique_key_loader(yaml: Any) -> Any:
    """``SafeLoader`` that refuses a duplicate key in the same mapping (except ``<<`` merge)."""
    cached = _LOADERS.get(id(yaml))
    if cached is not None:
        return cached

    class UniqueKeyLoader(yaml.SafeLoader):  # type: ignore[misc]
        pass

    def construct_mapping(loader: Any, node: Any, deep: bool = False) -> Any:
        seen: dict[Any, Any] = {}
        for key_node, _ in node.value:
            if key_node.tag == "tag:yaml.org,2002:merge":
                continue
            key = loader.construct_object(key_node, deep=True)
            try:
                first = seen.get(key)
            except TypeError:  # unhashable key: refused later by PyYAML
                continue
            mark = key_node.start_mark
            if first is not None:
                raise _DuplicateKeyError(
                    f"duplicate key {key!r} (line {mark.line + 1}, column {mark.column + 1}; "
                    f"first occurrence line {first.line + 1}): the second would overwrite "
                    "the first"
                )
            seen[key] = mark
        return yaml.SafeLoader.construct_mapping(loader, node, deep=deep)

    UniqueKeyLoader.add_constructor(
        yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, construct_mapping
    )
    _LOADERS[id(yaml)] = UniqueKeyLoader
    return UniqueKeyLoader


def read_config_file(path: str | Path) -> dict[str, Any]:
    """Read a JSON or YAML file and return the raw dictionary.

    Args:
        path: ``.json``, ``.yaml`` or ``.yml`` file.
    """
    path = Path(path)
    if not path.exists():
        raise ConfigError(f"file not found: {path}")
    text = path.read_text(encoding="utf-8")
    suffix = path.suffix.lower()
    if suffix == ".json":
        try:
            data = json.loads(text, object_pairs_hook=_unique_pairs)
        except _DuplicateKeyError as exc:
            raise ConfigError(f"{path}: {exc}") from None
        except json.JSONDecodeError as exc:
            raise ConfigError(
                f"{path}: invalid JSON line {exc.lineno}, column {exc.colno}"
            ) from None
    elif suffix in (".yaml", ".yml"):
        try:
            import yaml
        except ImportError:
            raise ConfigError(
                "YAML files require PyYAML (a petri-decide dependency, missing from this "
                "environment): pip install pyyaml"
            ) from None
        try:
            # SafeLoader subclass: no Python object construction.
            data = yaml.load(text, Loader=_unique_key_loader(yaml))
        except _DuplicateKeyError as exc:
            raise ConfigError(f"{path}: {exc}") from None
        except yaml.YAMLError as exc:
            mark = getattr(exc, "problem_mark", None)
            where = f", line {mark.line + 1}, column {mark.column + 1}" if mark else ""
            raise ConfigError(f"{path}: invalid YAML ({exc.__class__.__name__}{where})") from None
    else:
        raise ConfigError(f"{path}: unsupported extension (expected .json, .yaml, .yml)")
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: the root must be an object")
    return data


# -- elementary validators ----------------------------------------------------------


def _mapping(value: Any, where: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ConfigError(f"{where}: object expected")
    return value


def _sequence(value: Any, where: str) -> list[Any]:
    if not isinstance(value, list | tuple):
        raise ConfigError(f"{where}: list expected")
    return list(value)


def _keys(value: Mapping[str, Any], allowed: set[str], where: str) -> None:
    unknown = sorted(set(value) - allowed)
    if unknown:
        raise ConfigError(f"{where}: unknown key(s) {unknown}")


def _name(value: Any, where: str) -> str:
    if not isinstance(value, str) or not _NAME.match(value):
        raise ConfigError(f"{where}: invalid identifier {value!r}")
    return value


def _int(value: Any, where: str, minimum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{where}: integer expected")
    if minimum is not None and value < minimum:
        raise ConfigError(f"{where}: must be ≥ {minimum}")
    return value


def _unit(value: Any, where: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float) or not 0.0 <= value <= 1.0:
        raise ConfigError(f"{where}: number in [0, 1] expected")
    return float(value)


def _bool(value: Any, where: str) -> bool:
    if not isinstance(value, bool):
        raise ConfigError(f"{where}: boolean expected")
    return value


def _text(value: Any, where: str) -> str:
    if not isinstance(value, str):
        raise ConfigError(f"{where}: text expected")
    return value


def _weights(
    value: Any, where: str, places: set[str], *, allow_zero: bool = False
) -> dict[str, int]:
    result: dict[str, int] = {}
    for place, weight in _mapping(value, where).items():
        if place not in places:
            raise ConfigError(f"{where}.{place}: unknown place")
        result[place] = _int(weight, f"{where}.{place}", 0 if allow_zero else 1)
    return result


def _hook(value: Any, where: str) -> str | None:
    """Built-in hook name, or ``module:function`` path."""
    if value is None:
        return None
    text = _text(value, where)
    return text if ":" in text else _name(text, where)


def _no_parentheses(value: str, where: str) -> None:
    # Parentheses are reserved by the GLiNER2 syntax.
    if "(" in value or ")" in value:
        raise ConfigError(f"{where}: the characters '(' and ')' are forbidden")


# -- net ------------------------------------------------------------------------------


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


def _check_redirects(constraints: list[Constraint], where: str) -> None:
    """Refuse a ``redirect`` to a label that a constraint of the point can forbid.

    Rule: the ``redirect`` of a constraint cannot target **any** label forbidden by a
    constraint of the same point, itself included, **whatever its flag**. Detectors are
    arbitrary functions of the text: nothing guarantees that two different flags (``pii``
    and ``secret`` for example) are not raised on the same text, so any two constraints
    can be active at the same time. The gate stays safe if this rule is bypassed
    (configuration built in Python): the mass meant for a forbidden label is then
    removed.
    """
    for i, constraint in enumerate(constraints):
        if constraint.redirect is None:
            continue
        for j, other in enumerate(constraints):
            if constraint.redirect in other.forbid:
                raise ConfigError(
                    f"{where}[{i}].redirect: {constraint.redirect!r} is forbidden by "
                    f"{where}[{j}] (when: {other.when!r}); since two constraints can be "
                    "active at the same time, a redirect cannot target a forbidden label"
                )


def _parse_points(
    routing: Any, places: set[str], names: set[str], base_dir: Path
) -> list[DecisionPoint]:
    if routing is None:
        return []
    single = isinstance(routing, Mapping)
    entries = [routing] if single else _sequence(routing, "routing")
    points = [
        _parse_point(entry, "routing" if single else f"routing[{index}]", places, names, base_dir)
        for index, entry in enumerate(entries)
    ]
    _check_unique_points(points)
    return points


def _parse_point(
    raw_entry: Any, where: str, places: set[str], names: set[str], base_dir: Path
) -> DecisionPoint:
    """One ``routing`` entry; checks run in a fixed order (first error wins)."""
    entry = _mapping(raw_entry, where)
    _keys(entry, _POINT_KEYS, where)
    name = _name(entry.get("name", "route"), f"{where}.name")
    where = f"routing.{name}"

    source = _name(entry.get("source", "request"), f"{where}.source")
    if source not in places:
        raise ConfigError(f"{where}.source: unknown place {source!r}")
    labels = _parse_labels(entry, where, names)
    label_names = {label.name for label in labels}
    fallback, error = _parse_backups(entry, where, names)
    detectors = tuple(
        _name(d, f"{where}.detectors")
        for d in _sequence(entry.get("detectors", ["pii"]), f"{where}.detectors")
    )
    constraints = _parse_constraints(entry, where, detectors, label_names)
    examples = _parse_examples(entry, where, label_names)
    router = dict(_mapping(entry.get("router", {"type": "keyword"}), f"{where}.router"))
    conformal = _load_conformal(entry, where, name, label_names, base_dir)
    point = DecisionPoint(
        name=name,
        source=source,
        labels=tuple(labels),
        fallback=fallback,
        error=error,
        field=_name(entry["field"], f"{where}.field") if entry.get("field") is not None else None,
        tau=_unit(entry.get("tau", 0.75), f"{where}.tau"),
        instruction=_text(entry.get("instruction", ""), f"{where}.instruction"),
        detectors=detectors,
        constraints=tuple(constraints),
        router=MappingProxyType(router),
        examples=tuple(examples),
        whitespace_is_corruption=_bool(
            entry.get("whitespace_is_corruption", False),
            f"{where}.whitespace_is_corruption",
        ),
        max_chars=_int(entry.get("max_chars", _default_max_chars(router)), f"{where}.max_chars", 1),
        conformal=conformal,
        temperature=_temperature(entry, where),
        bias=MappingProxyType(_load_bias(entry, where, name, labels, base_dir)),
    )
    if router.get("type") in _GLINER_ROUTERS:
        _check_gliner_prompt(point, where)
    return point


_GLINER_ROUTERS = ("gliner", "gliner-onnx")


def _default_max_chars(router: Mapping[str, Any]) -> int:
    """2,000 characters for a GLiNER point (0.5.0), 20,000 otherwise."""
    return GLINER_MAX_CHARS if router.get("type") in _GLINER_ROUTERS else DEFAULT_MAX_CHARS


def _check_gliner_prompt(point: DecisionPoint, where: str) -> None:
    """Texts of a GLiNER point go verbatim into the prompt: no reserved marker (0.5.0).

    gliner2 refuses ``(``, ``)``, ``[P]``, ``[L]``... in the instruction and descriptions
    (``SchemaError`` at the first request, so every decision fell back with
    ``router_error``); the ONNX runtime sent them as is. Refused at load time instead.
    """
    check_prompt_text(point.instruction, f"{where}.instruction")
    for label in point.labels:
        check_prompt_text(label.description, f"{where}.labels.{label.name}.description")


def _parse_labels(entry: Mapping[str, Any], where: str, names: set[str]) -> list[LabelSpec]:
    labels: list[LabelSpec] = []
    for label_name, raw_label in _mapping(entry.get("labels"), f"{where}.labels").items():
        at = f"{where}.labels.{_name(label_name, f'{where}.labels')}"
        label_spec = _mapping(raw_label, at)
        _keys(label_spec, _LABEL_KEYS, at)
        transition = _name(label_spec.get("transition"), f"{at}.transition")
        if transition not in names:
            raise ConfigError(f"{at}.transition: unknown transition {transition!r}")
        description = _text(label_spec.get("description", ""), f"{at}.description")
        _no_parentheses(label_name, at)
        _no_parentheses(description, f"{at}.description")
        keywords = tuple(
            _text(k, f"{at}.keywords")
            for k in _sequence(label_spec.get("keywords", []), f"{at}.keywords")
        )
        tau = _unit(label_spec["tau"], f"{at}.tau") if "tau" in label_spec else None
        labels.append(LabelSpec(label_name, transition, description, keywords, tau))
    if not labels:
        raise ConfigError(f"{where}.labels: at least one label is required")
    return labels


def _parse_backups(entry: Mapping[str, Any], where: str, names: set[str]) -> tuple[str, str | None]:
    """``fallback`` (required) and ``error`` (optional) transitions of a point."""
    if "fallback" not in entry:
        raise ConfigError(f"{where}.fallback: required")
    fallback = _name(entry["fallback"], f"{where}.fallback")
    error = _name(entry["error"], f"{where}.error") if entry.get("error") is not None else None
    for key, value in (("fallback", fallback), ("error", error)):
        if value is not None and value not in names:
            raise ConfigError(f"{where}.{key}: unknown transition {value!r}")
    return fallback, error


def _parse_constraints(
    entry: Mapping[str, Any], where: str, detectors: tuple[str, ...], label_names: set[str]
) -> list[Constraint]:
    constraints: list[Constraint] = []
    for i, raw_constraint in enumerate(
        _sequence(entry.get("constraints", []), f"{where}.constraints")
    ):
        at = f"{where}.constraints[{i}]"
        raw = _mapping(raw_constraint, at)
        _keys(raw, {"when", "forbid", "redirect"}, at)
        when = _name(raw.get("when"), f"{at}.when")
        if when not in detectors:
            raise ConfigError(f"{at}.when: {when!r} is not in detectors")
        forbid = tuple(
            _name(f, f"{at}.forbid") for f in _sequence(raw.get("forbid"), f"{at}.forbid")
        )
        if not forbid or not set(forbid) <= label_names:
            raise ConfigError(f"{at}.forbid: non-empty list of existing labels expected")
        redirect = raw.get("redirect")
        if redirect is not None and redirect not in label_names:
            raise ConfigError(f"{at}.redirect: unknown label {redirect!r}")
        constraints.append(Constraint(when, forbid, redirect))
    _check_redirects(constraints, f"{where}.constraints")
    return constraints


def _parse_examples(entry: Mapping[str, Any], where: str, label_names: set[str]) -> list[Example]:
    examples: list[Example] = []
    for i, raw_example in enumerate(_sequence(entry.get("examples", []), f"{where}.examples")):
        at = f"{where}.examples[{i}]"
        raw = _mapping(raw_example, at)
        _keys(raw, {"text", "expect"}, at)
        expect = _text(raw.get("expect"), f"{at}.expect")
        if expect not in label_names and expect != FALLBACK:
            raise ConfigError(f"{at}.expect: unknown label {expect!r} (or 'fallback')")
        examples.append(Example(_text(raw.get("text"), f"{at}.text"), expect))
    return examples


def _load_conformal(
    entry: Mapping[str, Any], where: str, name: str, label_names: set[str], base_dir: Path
) -> ConformalCalibration | None:
    if entry.get("conformal") is None:
        return None
    path = Path(_text(entry["conformal"], f"{where}.conformal"))
    path = path if path.is_absolute() else base_dir / path
    try:
        conformal = ConformalCalibration.load(path)
    except (OSError, ValueError, KeyError) as exc:
        raise ConfigError(
            f"{where}.conformal: unreadable calibration ({type(exc).__name__})"
        ) from None
    if set(conformal.labels) != label_names:
        raise ConfigError(f"{where}.conformal: the calibrated labels do not match")
    if conformal.point and conformal.point != name:
        raise ConfigError(f"{where}.conformal: calibration of point {conformal.point!r}")
    return conformal


def _temperature(entry: Mapping[str, Any], where: str) -> float:
    try:
        return check_temperature(entry.get("temperature", 1.0), f"{where}.temperature")
    except ValueError as exc:
        raise ConfigError(str(exc)) from None


def _load_bias(
    entry: Mapping[str, Any], where: str, name: str, labels: list[LabelSpec], base_dir: Path
) -> dict[str, float]:
    """``bias``: inline ``{label: offset}`` or a file written by ``petri-decide fit-bias``."""
    raw = entry.get("bias")
    if raw is None:
        return {}
    names = [label.name for label in labels]
    if isinstance(raw, Mapping):
        values: Mapping[str, Any] = raw
    else:
        path = Path(_text(raw, f"{where}.bias"))
        path = path if path.is_absolute() else base_dir / path
        try:
            bias = LabelBias.load(path)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise ConfigError(
                f"{where}.bias: unreadable label bias file ({type(exc).__name__}: {exc})"
            ) from None
        if bias.point and bias.point != name:
            raise ConfigError(f"{where}.bias: label bias fitted for point {bias.point!r}")
        values = bias.offsets
    try:
        return check_bias(values, names, f"{where}.bias")
    except ValueError as exc:
        raise ConfigError(str(exc)) from None


def _check_unique_points(points: list[DecisionPoint]) -> None:
    seen_names: set[str] = set()
    seen_sources: set[str] = set()
    for point in points:
        if point.name in seen_names:
            raise ConfigError(f"routing: duplicate point name {point.name!r}")
        if point.source in seen_sources:
            raise ConfigError(f"routing.{point.name}.source: place already used by another point")
        seen_names.add(point.name)
        seen_sources.add(point.source)


def _parse_detectors(value: Any, points: list[DecisionPoint]) -> dict[str, Mapping[str, Any]]:
    """Declared custom detectors: ``name: {class, options} | {callable}`` (no import).

    A detector declared but used by no point is refused (probable typo).
    """
    used = {name for point in points for name in point.detectors}
    detectors: dict[str, Mapping[str, Any]] = {}
    for name, spec in _mapping(value, "detectors").items():
        at = f"detectors.{_name(name, 'detectors')}"
        detectors[name] = parse_detector_spec(spec, at)
        if name not in used:
            raise ConfigError(f"{at}: declared but used by no point (add it to routing.detectors)")
    return detectors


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
            for key in ("on_failure", "outcomes", "max_calls", "store"):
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


def load_config(
    source: str | Path | Mapping[str, Any], *, base_dir: str | Path | None = None
) -> WorkflowConfig:
    """Load and validate a configuration.

    Args:
        source: path of a ``.json``/``.yaml`` file or an already loaded dictionary.
        base_dir: directory used to resolve relative paths (by default, the file's; the
            current directory for a dictionary).
    """
    raw, directory = _read_source(source, base_dir)
    _keys(raw, _TOP_KEYS, "configuration")
    net_spec = _mapping(raw.get("net"), "net")
    _keys(net_spec, _NET_KEYS, "net")
    places_list = _parse_places(net_spec)
    places = set(places_list)
    initial = _weights(net_spec.get("initial", {}), "net.initial", places, allow_zero=True)
    terminal = _parse_terminal(net_spec, places)
    budgets = _parse_budgets(net_spec, places)

    raws = _parse_transitions(net_spec, places)
    consumed_terminal = sorted({p for raw in raws for p in raw.pre if p in terminal})
    if consumed_terminal:
        raise ConfigError(
            f"net.transitions: a terminal place cannot be consumed {consumed_terminal}"
        )
    points = _parse_points(raw.get("routing"), places, {raw.name for raw in raws}, directory)
    for point in points:
        if point.source in terminal:
            raise ConfigError(f"routing.{point.name}.source: cannot be a terminal place")
    transitions = _classify(raws, points)
    executors, humans = _parse_actors(raw)
    detectors = _parse_detectors(raw.get("detectors", {}), points)

    max_calls = net_spec.get("max_calls")
    net = Net(
        places=places_list,
        transitions=transitions,
        initial=initial,
        terminal=terminal,
        budgets=budgets,
        sites=[point.site() for point in points],
        max_fires=_int(net_spec.get("max_fires", 30), "net.max_fires", 1),
        max_calls=None if max_calls is None else _int(max_calls, "net.max_calls", 0),
        parallel=_bool(net_spec.get("parallel", True), "net.parallel"),
    )
    conflicts = certain_store_conflicts(net)
    if conflicts:
        raise ConfigError("store_conflict: " + "; ".join(conflicts))
    return WorkflowConfig(
        net=net,
        points=tuple(points),
        executors=MappingProxyType(executors),
        humans=MappingProxyType(humans),
        base_dir=directory,
        fingerprint=_fingerprint(raw, points),
        raw=MappingProxyType(dict(raw)),
        detectors=MappingProxyType(detectors),
    )


def _read_source(
    source: str | Path | Mapping[str, Any], base_dir: str | Path | None
) -> tuple[Mapping[str, Any], Path]:
    """Raw mapping and the directory used to resolve relative paths."""
    if isinstance(source, str | Path):
        path = Path(source)
        raw: Mapping[str, Any] = read_config_file(path)
        return raw, Path(base_dir) if base_dir is not None else path.resolve().parent
    raw = _mapping(source, "configuration")
    return raw, Path(base_dir) if base_dir is not None else Path.cwd()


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


def _parse_actors(
    raw: Mapping[str, Any],
) -> tuple[dict[str, Mapping[str, Any]], dict[str, Mapping[str, Any]]]:
    """``executors`` and ``humans`` (or the single ``human`` shortcut) sections."""
    executors: dict[str, Mapping[str, Any]] = {
        _name(name, "executors"): MappingProxyType(dict(_mapping(spec, f"executors.{name}")))
        for name, spec in _mapping(raw.get("executors", {}), "executors").items()
    }
    if "human" in raw and "humans" in raw:
        raise ConfigError("configuration: 'human' and 'humans' are mutually exclusive")
    humans_raw = (
        {DEFAULT_REVIEWER: raw["human"]}
        if "human" in raw
        else _mapping(raw.get("humans", {}), "humans")
    )
    humans: dict[str, Mapping[str, Any]] = {
        _name(name, "humans"): MappingProxyType(dict(_mapping(spec, f"humans.{name}")))
        for name, spec in humans_raw.items()
    }
    return executors, humans


def _fingerprint(raw: Mapping[str, Any], points: list[DecisionPoint]) -> str:
    payload: dict[str, Any] = {
        "config": raw,
        "conformal": {p.name: p.conformal.fingerprint for p in points if p.conformal},
    }
    biased = {p.name: dict(p.bias) for p in points if p.bias}
    if biased:
        # Only when used: fingerprints of configurations without bias are unchanged.
        payload["bias"] = biased
    try:
        return stable_hash(payload)
    except TypeError as exc:
        raise ConfigError(
            f"configuration: {exc}; a configuration only contains JSON/YAML values "
            "(texts, numbers, lists, objects)"
        ) from None
