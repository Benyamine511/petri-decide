"""Empreintes SHA-256 : l'audit référence les données sans jamais les contenir.

Une empreinte doit être **déterministe** : même valeur → même empreinte, d'un processus
à l'autre. :func:`canonical` ramène donc une valeur à du JSON pur avant hachage :

* JSON natif (``dict`` à clés textuelles, ``list``, ``str``, nombres, ``None``) :
  inchangé (les empreintes de configuration sont identiques à celles de 0.3.0) ;
* ``tuple`` → liste ; ``set`` / ``frozenset`` → liste **triée** (l'ordre d'itération d'un
  ensemble de textes change d'un processus à l'autre) ;
* modèle Pydantic → ``model_dump(mode="json")`` ; dataclass → ses champs (``asdict``) ;
  chemin (``pathlib.Path``) → texte ;
* clés ``int`` / ``float`` / ``bool`` / ``None`` → texte, comme ``json.dumps`` (une
  collision, par exemple ``{1: …, "1": …}``, est refusée) ;
* toute autre valeur lève ``TypeError`` (en 0.3.0 : ``repr``, qui contient souvent
  une adresse mémoire, donc une empreinte différente à chaque exécution).
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
from collections.abc import Mapping
from typing import Any


def sha256_text(text: str) -> str:
    """Empreinte ``sha256:<hex>`` d'un texte.

    Args:
        text: texte à hacher (UTF-8).

    Example:
        >>> sha256_text("abc")[:20]
        'sha256:ba7816bf8f01c'
    """
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def _key(key: Any) -> str:
    if isinstance(key, str):
        return key
    if key is None or isinstance(key, bool | int | float):
        return json.dumps(key)  # même conversion que json.dumps : 1 → "1", True → "true"
    if isinstance(key, tuple | frozenset):
        return json.dumps(canonical(key), sort_keys=True, ensure_ascii=False)
    raise TypeError(f"clé non canonicalisable pour une empreinte : {type(key).__name__}")


def canonical(value: Any) -> Any:
    """Forme JSON canonique de ``value`` (voir le module) ; ``TypeError`` si impossible."""
    if value is None or isinstance(value, str | bool | int | float):
        return value
    if isinstance(value, Mapping):
        result: dict[str, Any] = {}
        for key, item in value.items():
            text = _key(key)
            if text in result:
                raise TypeError(f"clés en collision pour une empreinte : {text!r}")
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
        f"valeur non canonicalisable pour une empreinte : {type(value).__name__} "
        "(attendu : JSON, tuple, ensemble, modèle Pydantic ou dataclass)"
    )


def canonical_payload(value: Any) -> str:
    """Texte haché par :func:`stable_hash` (format 0.3.0 pour le JSON natif)."""
    return json.dumps(canonical(value), sort_keys=True, ensure_ascii=False)


def stable_hash(value: Any) -> str:
    """Empreinte déterministe d'une valeur (voir le module) ; ``TypeError`` si impossible.

    Args:
        value: valeur JSON, ensemble, modèle Pydantic ou dataclass.
    """
    return sha256_text(canonical_payload(value))
