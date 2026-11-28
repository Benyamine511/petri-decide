"""Encoding of a run's values for the checkpoints.

**Reversible, typed** format: ``decode(json.loads(json.dumps(encode(v)))) == v`` for JSON
values, ``tuple``, ``set``/``frozenset``, dictionaries with non-text keys (``{1: "a"}``)
and **allowed** Pydantic models. Types JSON cannot represent are marked
``{"__petri__": "<type>", ...}``; an ordinary dictionary (text keys) stays a readable
JSON object. Any other value raises :class:`~petri_decide.errors.CheckpointError` **when
saving**: it fails early rather than discovering at resumption that a state cannot be
recovered.

Security: a checkpoint never designates code to import. A Pydantic model is restored
only if its class is in the ``models`` registry (``"module:Class"`` → class) passed to
:func:`decode`; otherwise :class:`CheckpointError`. The orchestrator puts there the
classes declared in the configuration (``output_model``, ``output_type``), those of
``Orchestrator(checkpoint_models=[...])`` and those encoded by the process.

0.3.0 checkpoints (``__pydantic__`` mark, tuples turned into lists, keys turned into
texts) remain readable, with the same losses as before for the last two cases.
"""

from __future__ import annotations

import inspect
import json
import typing
from collections.abc import Iterable, Mapping, MutableMapping
from typing import Any

from ..errors import CheckpointError

__all__ = [
    "decode",
    "encode",
    "executor_models",
    "model_key",
    "model_registry",
    "to_json",
]

_TAG = "__petri__"
_LEGACY_MODEL_TAG = "__pydantic__"
_RESERVED = (_TAG, _LEGACY_MODEL_TAG)


def model_key(cls: type) -> str:
    """``"module:Class"`` identifier of a class (key of the model registry)."""
    return f"{cls.__module__}:{cls.__qualname__}"


def _annotation_classes(annotation: Any, found: list[Any], depth: int = 0) -> None:
    """Classes contained in an annotation (``X | None``, ``list[X]``, ``Annotated``...)."""
    if depth > 6 or annotation is None:
        return
    if isinstance(annotation, type) and not typing.get_args(annotation):
        found.append(annotation)
        return
    for argument in typing.get_args(annotation):
        _annotation_classes(argument, found, depth + 1)


def executor_models(executor: Any) -> list[Any]:
    """Output classes of an executor, for resumption from a checkpoint.

    ``output_type`` / ``output_model`` (LLM executors), then the return annotation of the
    function (``PythonExecutor``, function or callable object passed to the orchestrator):
    ``def f(t) -> Analysis``, ``-> Analysis | None``, ``-> list[Analysis]``... Only the
    Pydantic classes are then kept by :func:`model_registry`.
    """
    found: list[Any] = [getattr(executor, name, None) for name in ("output_model", "output_type")]
    target = getattr(executor, "_function", executor)
    function = target if inspect.isfunction(target) or inspect.ismethod(target) else None
    if function is None and callable(target):
        function = getattr(target, "__call__", None)  # noqa: B004 - callable object
    if function is not None:
        try:
            hints = typing.get_type_hints(function)
        except Exception:  # noqa: BLE001 (unresolvable annotation: nothing to discover)
            hints = {}
        _annotation_classes(hints.get("return"), found)
    return found


def model_registry(classes: Iterable[Any]) -> dict[str, type]:
    """``{"module:Class": class}`` registry of the Pydantic classes of ``classes``."""
    registry: dict[str, type] = {}
    for cls in classes:
        if isinstance(cls, type) and callable(getattr(cls, "model_validate", None)):
            registry[model_key(cls)] = cls
    return registry


def _sorted_items(items: list[Any]) -> list[Any]:
    try:
        return sorted(items, key=lambda v: json.dumps(v, sort_keys=True))
    except (TypeError, ValueError):  # pragma: no cover - values already JSON-encoded
        return items


def encode(value: Any, *, models: MutableMapping[str, type] | None = None) -> Any:
    """JSON value equivalent to ``value`` (reversible with :func:`decode`).

    Args:
        value: JSON value, ``tuple``, ``set``/``frozenset``, dictionary (any keys) or
            Pydantic model, nested at will.
        models: if given, receives the class of each encoded Pydantic model (registry for
            resumption in the same process).
    """
    dump = getattr(value, "model_dump", None)
    if callable(dump) and callable(getattr(value, "model_validate", None)):
        cls = type(value)
        if models is not None:
            models[model_key(cls)] = cls
        return {_TAG: "model", "class": model_key(cls), "data": dump(mode="json")}
    if isinstance(value, Mapping):
        if all(isinstance(k, str) for k in value) and not any(k in value for k in _RESERVED):
            return {k: encode(v, models=models) for k, v in value.items()}
        return {
            _TAG: "dict",
            "items": [
                [encode(k, models=models), encode(v, models=models)] for k, v in value.items()
            ],
        }
    if isinstance(value, list):
        return [encode(v, models=models) for v in value]
    if isinstance(value, tuple):
        return {_TAG: "tuple", "items": [encode(v, models=models) for v in value]}
    if isinstance(value, set | frozenset):
        kind = "frozenset" if isinstance(value, frozenset) else "set"
        return {_TAG: kind, "items": _sorted_items([encode(v, models=models) for v in value])}
    try:
        json.dumps(value)
    except (TypeError, ValueError):
        raise CheckpointError(
            f"value not serializable in a checkpoint: {type(value).__name__} "
            "(use JSON values, tuples/sets or Pydantic models)"
        ) from None
    return value


def _model(name: Any, data: Any, models: Mapping[str, type] | None) -> Any:
    cls = (models or {}).get(str(name))
    if cls is None:
        raise CheckpointError(
            f"checkpoint: model {name!r} not allowed (a checkpoint never imports code); "
            "declare the class as the output_model / output_type of an executor or pass "
            "it to Orchestrator(checkpoint_models=[...])"
        )
    return cls.model_validate(data)  # type: ignore[attr-defined]


def decode(value: Any, *, models: Mapping[str, type] | None = None) -> Any:
    """Inverse of :func:`encode`.

    Args:
        value: value produced by :func:`encode` (read back from a checkpoint).
        models: ``{"module:Class": class}`` registry of the allowed models (see
            :func:`model_registry`). A model absent from the registry raises
            ``CheckpointError``.
    """
    if isinstance(value, dict):
        tag = value.get(_TAG)
        if tag is not None:
            items = value.get("items", [])
            if tag == "model":
                return _model(value.get("class"), value.get("data"), models)
            if tag == "tuple":
                return tuple(decode(v, models=models) for v in items)
            if tag == "set":
                return {decode(v, models=models) for v in items}
            if tag == "frozenset":
                return frozenset(decode(v, models=models) for v in items)
            if tag == "dict":
                return {decode(k, models=models): decode(v, models=models) for k, v in items}
            raise CheckpointError(f"checkpoint: unknown encoded type {tag!r}")
        if _LEGACY_MODEL_TAG in value and set(value) == {_LEGACY_MODEL_TAG, "data"}:
            return _model(value[_LEGACY_MODEL_TAG], value["data"], models)  # format 0.3.0
        return {k: decode(v, models=models) for k, v in value.items()}
    if isinstance(value, list):
        return [decode(v, models=models) for v in value]
    return value


def to_json(value: Any) -> Any:
    """Readable (non-reversible) JSON representation for ``Result.to_dict``.

    Shape unchanged since 0.3.0: model → ``{"__pydantic__": "module:Class", "data": ...}``,
    tuple → list, keys converted to text.
    """
    dump = getattr(value, "model_dump", None)
    if callable(dump):
        return {_LEGACY_MODEL_TAG: model_key(type(value)), "data": dump(mode="json")}
    if isinstance(value, Mapping):
        return {str(k): to_json(v) for k, v in value.items()}
    if isinstance(value, list | tuple | set | frozenset):
        items = [to_json(v) for v in value]
        return _sorted_items(items) if isinstance(value, set | frozenset) else items
    try:
        json.dumps(value)
    except (TypeError, ValueError):
        raise CheckpointError(f"value not serializable: {type(value).__name__}") from None
    return value
