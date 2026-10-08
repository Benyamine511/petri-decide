"""Encodage des valeurs d'un run pour les checkpoints.

Format **réversible et typé** : ``decode(json.loads(json.dumps(encode(v)))) == v`` pour
les valeurs JSON, les ``tuple``, ``set``/``frozenset``, les dictionnaires à clés non
textuelles (``{1: "a"}``) et les modèles Pydantic **autorisés**. Les types que JSON ne
représente pas sont marqués ``{"__petri__": "<type>", ...}`` ; un dictionnaire ordinaire
(clés textuelles) reste un objet JSON lisible. Toute autre valeur lève
:class:`~petri_decide.errors.CheckpointError` **au moment de la sauvegarde** : on échoue
tôt plutôt que de découvrir à la reprise qu'un état est irrécupérable.

Sécurité : un checkpoint ne désigne jamais du code à importer. Un modèle Pydantic n'est
restauré que si sa classe figure dans le registre ``models`` (``"module:Classe"`` →
classe) passé à :func:`decode` ; sinon :class:`CheckpointError`. L'orchestrateur y met
les classes déclarées dans la configuration (``output_model``, ``output_type``), celles
de ``Orchestrator(checkpoint_models=[...])`` et celles encodées par le processus.

Les checkpoints 0.3.0 (marque ``__pydantic__``, tuples devenus listes, clés devenues
textes) restent lisibles, avec les mêmes pertes qu'avant pour ces deux derniers cas.
"""

from __future__ import annotations

import inspect
import json
import typing
from collections.abc import Iterable, Mapping, MutableMapping
from typing import Any

from ..errors import CheckpointError

_TAG = "__petri__"
_LEGACY_MODEL_TAG = "__pydantic__"
_RESERVED = (_TAG, _LEGACY_MODEL_TAG)


def model_key(cls: type) -> str:
    """Identifiant ``"module:Classe"`` d'une classe (clé du registre de modèles)."""
    return f"{cls.__module__}:{cls.__qualname__}"


def _annotation_classes(annotation: Any, found: list[Any], depth: int = 0) -> None:
    """Classes contenues dans une annotation (``X | None``, ``list[X]``, ``Annotated``...)."""
    if depth > 6 or annotation is None:
        return
    if isinstance(annotation, type) and not typing.get_args(annotation):
        found.append(annotation)
        return
    for argument in typing.get_args(annotation):
        _annotation_classes(argument, found, depth + 1)


def executor_models(executor: Any) -> list[Any]:
    """Classes de sortie d'un exécutant, pour la reprise depuis un checkpoint.

    ``output_type`` / ``output_model`` (exécutants LLM), puis l'annotation de retour de la
    fonction (``PythonExecutor``, fonction ou objet appelable passé à l'orchestrateur) :
    ``def f(t) -> Analyse``, ``-> Analyse | None``, ``-> list[Analyse]``... Seules les
    classes Pydantic sont retenues ensuite par :func:`model_registry`.
    """
    found: list[Any] = [getattr(executor, name, None) for name in ("output_model", "output_type")]
    target = getattr(executor, "_function", executor)
    function = target if inspect.isfunction(target) or inspect.ismethod(target) else None
    if function is None and callable(target):
        function = getattr(target, "__call__", None)  # noqa: B004 - objet appelable
    if function is not None:
        try:
            hints = typing.get_type_hints(function)
        except Exception:  # noqa: BLE001 (annotation non résoluble : rien à découvrir)
            hints = {}
        _annotation_classes(hints.get("return"), found)
    return found


def model_registry(classes: Iterable[Any]) -> dict[str, type]:
    """Registre ``{"module:Classe": classe}`` des classes Pydantic de ``classes``."""
    registry: dict[str, type] = {}
    for cls in classes:
        if isinstance(cls, type) and callable(getattr(cls, "model_validate", None)):
            registry[model_key(cls)] = cls
    return registry


def _sorted_items(items: list[Any]) -> list[Any]:
    try:
        return sorted(items, key=lambda v: json.dumps(v, sort_keys=True))
    except (TypeError, ValueError):  # pragma: no cover - valeurs déjà encodées en JSON
        return items


def encode(value: Any, *, models: MutableMapping[str, type] | None = None) -> Any:
    """Valeur JSON équivalente à ``value`` (réversible avec :func:`decode`).

    Args:
        value: valeur JSON, ``tuple``, ``set``/``frozenset``, dictionnaire (clés
            quelconques) ou modèle Pydantic, imbriqués à volonté.
        models: si fourni, reçoit la classe de chaque modèle Pydantic encodé (registre
            pour la reprise dans le même processus).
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
            f"valeur non sérialisable dans un checkpoint : {type(value).__name__} "
            "(utilisez des valeurs JSON, des tuples/ensembles ou des modèles Pydantic)"
        ) from None
    return value


def _model(name: Any, data: Any, models: Mapping[str, type] | None) -> Any:
    cls = (models or {}).get(str(name))
    if cls is None:
        raise CheckpointError(
            f"checkpoint : modèle {name!r} non autorisé (un checkpoint n'importe jamais de "
            "code) ; déclarez la classe comme output_model / output_type d'un exécutant "
            "ou passez-la à Orchestrator(checkpoint_models=[...])"
        )
    return cls.model_validate(data)  # type: ignore[attr-defined]


def decode(value: Any, *, models: Mapping[str, type] | None = None) -> Any:
    """Inverse de :func:`encode`.

    Args:
        value: valeur produite par :func:`encode` (relue depuis un checkpoint).
        models: registre ``{"module:Classe": classe}`` des modèles autorisés (voir
            :func:`model_registry`). Un modèle absent du registre lève ``CheckpointError``.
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
            raise CheckpointError(f"checkpoint : type encodé inconnu {tag!r}")
        if _LEGACY_MODEL_TAG in value and set(value) == {_LEGACY_MODEL_TAG, "data"}:
            return _model(value[_LEGACY_MODEL_TAG], value["data"], models)  # format 0.3.0
        return {k: decode(v, models=models) for k, v in value.items()}
    if isinstance(value, list):
        return [decode(v, models=models) for v in value]
    return value


def to_json(value: Any) -> Any:
    """Représentation JSON lisible (non réversible) pour ``Result.to_dict``.

    Forme inchangée depuis 0.3.0 : modèle → ``{"__pydantic__": "module:Classe", "data": ...}``,
    tuple → liste, clés converties en texte.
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
        raise CheckpointError(f"valeur non sérialisable : {type(value).__name__}") from None
    return value
