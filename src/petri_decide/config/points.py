"""``routing`` section: decision points, labels, constraints, calibration; ``detectors``."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Any

from ..errors import ConfigError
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
from .primitives import (
    _bool,
    _int,
    _keys,
    _mapping,
    _name,
    _no_parentheses,
    _sequence,
    _text,
    _unit,
)

__all__ = [
    "_LABEL_KEYS",
    "_POINT_KEYS",
    "_parse_detectors",
    "_parse_points",
]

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
