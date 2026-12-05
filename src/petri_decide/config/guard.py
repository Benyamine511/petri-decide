"""``output_guard`` section and the output keys of the transitions (0.7.0)."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from types import MappingProxyType
from typing import Any

from ..errors import ConfigError
from ..net.model import Kind, Transition
from .primitives import _keys, _mapping, _name, _sequence

__all__ = [
    "OUTPUT_POLICIES",
    "check_output_policies",
    "parse_output_guard",
    "transition_output_keys",
]

OUTPUT_POLICIES = ("allow", "redact", "block", "review")
_GUARD_KEYS = {"policy", "detectors", "review_outcome"}
DEFAULT_OUTPUT_DETECTORS = ("pii", "secret")
_IMPORT_PATH = re.compile(r"[A-Za-z_][\w.]*:[A-Za-z_][\w.]*")


def _policy(value: Any, where: str) -> str:
    if value not in OUTPUT_POLICIES:
        raise ConfigError(
            f"{where}: unknown policy {value!r} (expected: {', '.join(OUTPUT_POLICIES)})"
        )
    return str(value)


def parse_output_guard(raw: Any) -> Mapping[str, Any] | None:
    """Root key ``output_guard``: ``{policy, detectors, review_outcome}`` or ``None``."""
    if raw is None:
        return None
    spec = _mapping(raw, "output_guard")
    _keys(spec, _GUARD_KEYS, "output_guard")
    detectors = spec.get("detectors", DEFAULT_OUTPUT_DETECTORS)
    names = tuple(
        _name(d, "output_guard.detectors") for d in _sequence(detectors, "output_guard.detectors")
    )
    if not names:
        raise ConfigError("output_guard.detectors: at least one detector is required")
    return MappingProxyType(
        {
            "policy": _policy(spec.get("policy", "block"), "output_guard.policy"),
            "detectors": names,
            "review_outcome": _name(
                spec.get("review_outcome", "review"), "output_guard.review_outcome"
            ),
        }
    )


def transition_output_keys(spec: Mapping[str, Any], at: str) -> dict[str, Any]:
    """``output_policy`` and ``output_schema`` of an executor transition."""
    keys: dict[str, Any] = {}
    if "output_policy" in spec:
        keys["output_policy"] = _policy(spec["output_policy"], f"{at}.output_policy")
    if "output_schema" in spec:
        schema = spec["output_schema"]
        if not isinstance(schema, str) or not _IMPORT_PATH.fullmatch(schema):
            raise ConfigError(f"{at}.output_schema: 'module:Name' expected")
        keys["output_schema"] = schema
    return keys


def check_output_policies(
    transitions: Iterable[Transition], guard: Mapping[str, Any] | None
) -> None:
    """A ``review`` policy needs its business outcome, so that ``verify`` proves the branch."""
    outcome = guard["review_outcome"] if guard else "review"
    for t in transitions:
        if t.kind is not Kind.EXECUTE:
            continue
        policy = t.output_policy or (guard["policy"] if guard else "allow")
        if policy == "review" and outcome not in t.outcomes:
            raise ConfigError(
                f"net.transitions.{t.name}: output policy review needs the business "
                f"outcome {outcome!r} in outcomes (the branch taken by a flagged output)"
            )
