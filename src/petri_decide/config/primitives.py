"""Elementary validators of the configuration (internal to :mod:`petri_decide.config`)."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from ..errors import ConfigError

__all__ = [
    "_bool",
    "_hook",
    "_int",
    "_keys",
    "_mapping",
    "_name",
    "_no_parentheses",
    "_sequence",
    "_text",
    "_unit",
    "_weights",
]

# Identifier: a letter (accented ones included) or "_", then letters, digits, "_" or "-".
_NAME = re.compile(r"^[^\W\d][\w-]*$")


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
