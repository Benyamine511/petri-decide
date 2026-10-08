"""Encodage des valeurs d'un run pour les checkpoints.

Les sorties doivent être sérialisables en JSON, ou être des ``BaseModel`` Pydantic
(restaurés à l'identique si leur classe est importable). Toute autre valeur lève
:class:`~petri_decide.errors.CheckpointError` **au moment de la sauvegarde** : on
échoue tôt plutôt que de découvrir à la reprise qu'un état est irrécupérable.
"""

from __future__ import annotations

import importlib
import json
from typing import Any

from ..errors import CheckpointError

_MODEL_TAG = "__pydantic__"


def encode(value: Any) -> Any:
    """Valeur JSON équivalente à ``value``."""
    dump = getattr(value, "model_dump", None)
    if callable(dump):
        cls = type(value)
        return {_MODEL_TAG: f"{cls.__module__}:{cls.__qualname__}", "data": dump(mode="json")}
    if isinstance(value, dict):
        return {str(k): encode(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [encode(v) for v in value]
    try:
        json.dumps(value)
    except (TypeError, ValueError):
        raise CheckpointError(f"valeur non sérialisable : {type(value).__name__}") from None
    return value


def decode(value: Any) -> Any:
    """Inverse de :func:`encode`.

    Un modèle dont la classe est introuvable redevient un simple ``dict``.
    """
    if isinstance(value, dict):
        if _MODEL_TAG in value and set(value) == {_MODEL_TAG, "data"}:
            module_name, _, qualname = str(value[_MODEL_TAG]).partition(":")
            try:
                target: Any = importlib.import_module(module_name)
                for part in qualname.split("."):
                    target = getattr(target, part)
                return target.model_validate(value["data"])
            except (ImportError, AttributeError):
                return value["data"]
        return {k: decode(v) for k, v in value.items()}
    if isinstance(value, list):
        return [decode(v) for v in value]
    return value
