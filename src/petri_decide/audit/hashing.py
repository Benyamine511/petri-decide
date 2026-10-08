"""Empreintes SHA-256 : l'audit référence les données sans jamais les contenir."""

from __future__ import annotations

import hashlib
import json
from typing import Any


def sha256_text(text: str) -> str:
    """Empreinte ``sha256:<hex>`` d'un texte."""
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def _default(value: Any) -> Any:
    dump = getattr(value, "model_dump", None)  # objets Pydantic
    if callable(dump):
        return dump(mode="json")
    return repr(value)


def stable_hash(value: Any) -> str:
    """Empreinte d'une valeur quelconque, indépendante de l'ordre des clés."""
    payload = json.dumps(value, sort_keys=True, ensure_ascii=False, default=_default)
    return sha256_text(payload)
