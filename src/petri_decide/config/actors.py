"""``executors`` and ``humans`` sections (validated, never imported here)."""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Any

from ..errors import ConfigError
from ..human.policies import DEFAULT_REVIEWER
from .primitives import _mapping, _name

__all__ = [
    "_parse_actors",
]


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
