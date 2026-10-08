"""Construction d'un routeur à partir de la clé ``router`` d'un point de décision."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ..errors import ConfigError
from .gliner import (
    DEFAULT_MODEL,
    DEFAULT_TASK,
    GlinerOnnxRouter,
    GlinerRouter,
    check_prompt_text,
    check_task_name,
)
from .keyword import KeywordRouter
from .labels import Router
from .plugins import ROUTER_KEYS, build_python_router
from .point import DecisionPoint

ROUTER_TYPES = ("keyword", "gliner", "gliner-onnx", "python")

_ALLOWED: dict[str, set[str]] = {
    "keyword": {"type", "prior", "weight", "ambiguity", "ambiguity_temperature"},
    "gliner": {"type", "model", "device", "threads", "few_shot", "task", "default_instruction"},
    "gliner-onnx": {
        "type",
        "export_dir",
        "model_file",
        "few_shot",
        "threads",
        "task",
        "default_instruction",
    },
    "python": set(ROUTER_KEYS),
}


def few_shot_examples(point: DecisionPoint) -> tuple[tuple[str, str], ...]:
    """Exemples passés au modèle GLiNER : seulement avec ``few_shot: true`` (0.4.1).

    Les ``examples`` d'un point sont d'abord des **contrôles** (``verify``, ``doctor``).
    Les injecter dans le prompt les rend circulaires et, mesuré sur le workflow de
    référence, fait chuter l'exactitude (28/30 → 15/30) : c'est donc un choix explicite,
    identique pour ``gliner`` et ``gliner-onnx``. Les exemples ``fallback`` ne sont jamais
    transmis (ce n'est pas un label).
    """
    few_shot = point.router.get("few_shot", False)
    if not isinstance(few_shot, bool):
        raise ConfigError(f"routing.{point.name}.router.few_shot : booléen attendu")
    if not few_shot:
        return ()
    examples = tuple(
        (ex.text, ex.expect) for ex in point.examples if ex.expect in point.label_names
    )
    for index, (text, _) in enumerate(examples):
        check_prompt_text(text, f"routing.{point.name}.examples[{index}].text (few_shot)")
    return examples


def _threads(spec: Mapping[str, Any], where: str) -> int | None:
    threads = spec.get("threads")
    if threads is None:
        return None
    if isinstance(threads, bool) or not isinstance(threads, int) or threads < 1:
        raise ConfigError(f"{where}.threads : positive integer expected")
    return threads


def _prompt_options(spec: Mapping[str, Any], where: str) -> dict[str, Any]:
    """``task`` and ``default_instruction`` keys shared by both GLiNER routers."""
    options: dict[str, Any] = {
        "task": check_task_name(spec.get("task", DEFAULT_TASK), f"{where}.task")
    }
    if "default_instruction" in spec:
        value = spec["default_instruction"]
        if not isinstance(value, str):
            raise ConfigError(f"{where}.default_instruction : text expected")
        options["default_instruction"] = check_prompt_text(value, f"{where}.default_instruction")
    return options


def build_router(point: DecisionPoint, base_dir: Path) -> Router:
    """Instancie le routeur décrit par ``point.router`` (``type`` + paramètres).

    Args:
        point: point de décision dont la clé ``router`` est lue.
        base_dir: dossier de la configuration (chemins relatifs, modules maison).
    """
    spec: Mapping[str, Any] = point.router
    kind = spec.get("type", "keyword")
    where = f"routing.{point.name}.router"
    if kind not in _ALLOWED:
        raise ConfigError(f"{where}.type : {kind!r} inconnu (attendu : {', '.join(ROUTER_TYPES)})")
    unknown = sorted(set(spec) - _ALLOWED[kind])
    if unknown:
        raise ConfigError(f"{where} : clé(s) inconnue(s) {unknown}")

    if kind == "python":
        router: Router = build_python_router(spec, base_dir, where)
        return router
    if kind == "keyword":
        return KeywordRouter(
            prior=spec.get("prior"),
            weight=float(spec.get("weight", 3.0)),
            ambiguity=tuple(spec.get("ambiguity", ())),
            ambiguity_temperature=float(spec.get("ambiguity_temperature", 2.0)),
        )
    examples = few_shot_examples(point)
    options = _prompt_options(spec, where)
    if kind == "gliner":
        return GlinerRouter(
            str(spec.get("model", DEFAULT_MODEL)),
            device=str(spec.get("device", "cpu")),
            threads=_threads(spec, where),
            examples=examples,
            **options,
        )
    if "export_dir" not in spec:
        raise ConfigError(f"{where}.export_dir : obligatoire pour gliner-onnx")
    export_dir = Path(spec["export_dir"])
    if not export_dir.is_absolute():
        export_dir = base_dir / export_dir
    return GlinerOnnxRouter(
        export_dir,
        model_file=str(spec.get("model_file", "model.onnx")),
        examples=examples,
        threads=_threads(spec, where),
        **options,
    )
