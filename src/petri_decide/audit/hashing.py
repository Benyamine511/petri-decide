"""SHA-256 fingerprints: the audit references data without ever containing it.

A fingerprint must be **deterministic**: same value → same fingerprint, from one process
to another. :func:`canonical` therefore reduces a value to pure JSON before hashing:

* native JSON (``dict`` with text keys, ``list``, ``str``, numbers, ``None``):
  unchanged (configuration fingerprints are identical to those of 0.3.0);
* ``tuple`` → list; ``set`` / ``frozenset`` → **sorted** list (the iteration order of a
  set of texts changes from one process to another);
* Pydantic model → ``model_dump(mode="json")``; dataclass → its fields (``asdict``);
  path (``pathlib.Path``) → text;
* ``int`` / ``float`` / ``bool`` / ``None`` keys → text, like ``json.dumps`` (a
  collision, for example ``{1: ..., "1": ...}``, is refused);
* any other value raises ``TypeError`` (in 0.3.0: ``repr``, which often contains a
  memory address, hence a different fingerprint at every execution);
* ``NaN`` and infinities raise ``ValueError`` (0.6.0: they are not JSON), also as a dict
  key (0.8.1: a ``NaN`` key became the text ``"NaN"`` and slipped through);
* a cyclic value, or one nested deeper than 200 levels, raises ``TypeError`` (round 3b;
  :class:`NestedTooDeep` for the depth, 0.8.1).

:func:`canonical_json` is the **single** serialization behind every fingerprint of the
package (0.6.0, RevueCode m2): configuration and value fingerprints (spaced separators,
0.3.0 format), audit chaining and checkpoint MAC (``compact=True``), conformal
calibration (``ensure_ascii=True``, 0.5.0 format). The formats are unchanged for the
values that 0.5.0 accepted.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import math
import os
from collections.abc import Mapping
from typing import Any

__all__ = [
    "MAX_NESTING",
    "NestedTooDeep",
    "canonical",
    "canonical_json",
    "canonical_payload",
    "sha256_text",
    "stable_hash",
]


def sha256_text(text: str) -> str:
    """``sha256:<hex>`` fingerprint of a text.

    Args:
        text: text to hash (UTF-8).

    Example:
        >>> sha256_text("abc")[:20]
        'sha256:ba7816bf8f01c'
    """
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def _key(key: Any) -> str:
    if isinstance(key, str):
        return key
    if isinstance(key, float) and not math.isfinite(key):
        # 0.8.1 (external audit of 0.8.0, B2): json.dumps(nan) is the text "NaN", so a
        # non-finite key used to pass the non-finite check of the values.
        raise ValueError(f"non-finite float key ({key!r}) has no JSON form")
    if key is None or isinstance(key, bool | int | float):
        return json.dumps(key)  # same conversion as json.dumps: 1 → "1", True → "true"
    if isinstance(key, tuple | frozenset):
        return json.dumps(canonical(key), sort_keys=True, ensure_ascii=False)
    raise TypeError(f"key cannot be canonicalized for a fingerprint: {type(key).__name__}")


_MAX_DEPTH = 200
MAX_NESTING = _MAX_DEPTH
"""Deepest nesting with a canonical form (levels of containers): beyond, ``NestedTooDeep``."""


class NestedTooDeep(TypeError):
    """A value nested deeper than :data:`MAX_NESTING` levels has no canonical form (0.8.1)."""


def canonical(value: Any) -> Any:
    """Canonical JSON form of ``value`` (see the module); ``TypeError`` if impossible.

    A cyclic value, or one nested deeper than 200 levels, has no canonical form either
    (round 3b: it raised ``RecursionError``, which escaped the run).
    """
    try:
        return _canonical(value, 0, set())
    except RecursionError:  # a cyclic or very deep dataclass (``asdict``) or model
        raise NestedTooDeep(
            f"value nested too deep for a fingerprint (more than {_MAX_DEPTH})"
        ) from None


def _canonical(value: Any, depth: int, active: set[int]) -> Any:
    if value is None or isinstance(value, str | bool | int | float):
        return value
    if depth > _MAX_DEPTH:
        raise NestedTooDeep(f"value nested too deep for a fingerprint (more than {_MAX_DEPTH})")
    if id(value) in active:
        raise TypeError("cyclic value cannot be canonicalized for a fingerprint")
    active.add(id(value))
    try:
        return _canonical_container(value, depth + 1, active)
    finally:
        active.discard(id(value))


def _canonical_container(value: Any, depth: int, active: set[int]) -> Any:
    if isinstance(value, Mapping):
        result: dict[str, Any] = {}
        for key, item in value.items():
            text = _key(key)
            if text in result:
                raise TypeError(f"colliding keys for a fingerprint: {text!r}")
            result[text] = _canonical(item, depth, active)
        return result
    if isinstance(value, list | tuple):
        return [_canonical(item, depth, active) for item in value]
    if isinstance(value, set | frozenset):
        items = [_canonical(item, depth, active) for item in value]
        return sorted(items, key=lambda v: json.dumps(v, sort_keys=True, ensure_ascii=False))
    dump = getattr(value, "model_dump", None)  # Pydantic models
    if callable(dump):
        return _canonical(dump(mode="json"), depth, active)
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return _canonical(dataclasses.asdict(value), depth, active)
    if isinstance(value, os.PathLike):
        return os.fspath(value)
    raise TypeError(
        f"value cannot be canonicalized for a fingerprint: {type(value).__name__} "
        "(expected: JSON, tuple, set, Pydantic model or dataclass)"
    )


def canonical_json(value: Any, *, compact: bool = False, ensure_ascii: bool = False) -> str:
    """Canonical JSON text of ``value``: the basis of every fingerprint (0.6.0, m2).

    Keys sorted, value reduced by :func:`canonical` (``TypeError`` for a value without
    canonical form, never ``repr``), ``NaN``/infinities refused (``ValueError``).

    Args:
        value: value to serialize.
        compact: no spaces after ``,`` and ``:`` (audit chaining, checkpoint MAC).
        ensure_ascii: escape non-ASCII characters (conformal calibration fingerprint).
    """
    return json.dumps(
        canonical(value),
        sort_keys=True,
        ensure_ascii=ensure_ascii,
        allow_nan=False,
        separators=(",", ":") if compact else None,
    )


def canonical_payload(value: Any) -> str:
    """Text hashed by :func:`stable_hash` (0.3.0 format for native JSON)."""
    return canonical_json(value)


def stable_hash(value: Any) -> str:
    """Deterministic fingerprint of a value (see the module); ``TypeError`` if impossible.

    Args:
        value: JSON value, set, Pydantic model or dataclass.
    """
    return sha256_text(canonical_payload(value))
