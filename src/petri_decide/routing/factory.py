"""Construction d'un routeur à partir de la clé ``router`` d'un point de décision."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ..errors import ConfigError
from .gliner import DEFAULT_MODEL, GlinerOnnxRouter, GlinerRouter
from .keyword import KeywordRouter
from .labels import Router
from .plugins import ROUTER_KEYS, build_python_router
from .point import DecisionPoint

ROUTER_TYPES = ("keyword", "gliner", "gliner-onnx", "python")

_ALLOWED: dict[str, set[str]] = {
    "keyword": {"type", "prior", "weight", "ambiguity", "ambiguity_temperature"},
    "gliner": {"type", "model", "device", "threads"},
    "gliner-onnx": {"type", "export_dir", "model_file"},
    "python": set(ROUTER_KEYS),
}


def build_router(point: DecisionPoint, base_dir: Path) -> Router:
    """Instancie le routeur décrit par ``point.router`` (``type`` + paramètres)."""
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
    if kind == "gliner":
        examples = tuple(
            (ex.text, ex.expect) for ex in point.examples if ex.expect in point.label_names
        )
        return GlinerRouter(
            str(spec.get("model", DEFAULT_MODEL)),
            device=str(spec.get("device", "cpu")),
            threads=spec.get("threads"),
            examples=examples,
        )
    if "export_dir" not in spec:
        raise ConfigError(f"{where}.export_dir : obligatoire pour gliner-onnx")
    export_dir = Path(spec["export_dir"])
    if not export_dir.is_absolute():
        export_dir = base_dir / export_dir
    return GlinerOnnxRouter(export_dir, model_file=str(spec.get("model_file", "model.onnx")))
