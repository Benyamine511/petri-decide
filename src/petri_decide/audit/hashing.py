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
  memory address, hence a different fingerprint at every execution).
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
from collections.abc import Mapping
from typing import Any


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
    if key is None or isinstance(key, bool | int | float):
        return json.dumps(key)  # same conversion as json.dumps: 1 → "1", True → "true"
    if isinstance(key, tuple | frozenset):
        return json.dumps(canonical(key), sort_keys=True, ensure_ascii=False)
    raise TypeError(f"key cannot be canonicalized for a fingerprint: {type(key).__name__}")


def canonical(value: Any) -> Any:
    """Canonical JSON form of ``value`` (see the module); ``TypeError`` if impossible."""
    if value is None or isinstance(value, str | bool | int | float):
        return value
    if isinstance(value, Mapping):
        result: dict[str, Any] = {}
        for key, item in value.items():
            text = _key(key)
            if text in result:
                raise TypeError(f"colliding keys for a fingerprint: {text!r}")
            result[text] = canonical(item)
        return result
    if isinstance(value, list | tuple):
        return [canonical(item) for item in value]
    if isinstance(value, set | frozenset):
        items = [canonical(item) for item in value]
        return sorted(items, key=lambda v: json.dumps(v, sort_keys=True, ensure_ascii=False))
    dump = getattr(value, "model_dump", None)  # objets Pydantic
    if callable(dump):
        return canonical(dump(mode="json"))
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return canonical(dataclasses.asdict(value))
    if isinstance(value, os.PathLike):
        return os.fspath(value)
    raise TypeError(
        f"value cannot be canonicalized for a fingerprint: {type(value).__name__} "
        "(expected: JSON, tuple, set, Pydantic model or dataclass)"
    )


def canonical_payload(value: Any) -> str:
    """Text hashed by :func:`stable_hash` (0.3.0 format for native JSON)."""
    return json.dumps(canonical(value), sort_keys=True, ensure_ascii=False)


def stable_hash(value: Any) -> str:
    """Deterministic fingerprint of a value (see the module); ``TypeError`` if impossible.

    Args:
        value: JSON value, set, Pydantic model or dataclass.
    """
    return sha256_text(canonical_payload(value))
