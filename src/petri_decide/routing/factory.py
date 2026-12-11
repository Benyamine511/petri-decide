"""Build a router from the ``router`` key of a decision point."""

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
    check_revision,
    check_task_name,
)
from .keyword import KeywordRouter
from .labels import Router
from .plugins import ROUTER_KEYS, build_python_router
from .point import DecisionPoint
from .strands_decider import OPTIONS as STRANDS_DECIDER_OPTIONS
from .strands_decider import ROUTER_TYPE as STRANDS_DECIDER
from .strands_decider import build_strands_decider_router

__all__ = [
    "ROUTER_TYPES",
    "build_router",
    "few_shot_examples",
]

ROUTER_TYPES = ("keyword", STRANDS_DECIDER, "gliner", "gliner-onnx", "python")

_ALLOWED: dict[str, set[str]] = {
    "keyword": {"type", "prior", "weight", "ambiguity", "ambiguity_temperature"},
    "gliner": {
        "type",
        "model",
        "revision",
        "device",
        "threads",
        "few_shot",
        "task",
        "default_instruction",
    },
    "gliner-onnx": {
        "type",
        "export_dir",
        "model_file",
        "few_shot",
        "threads",
        "task",
        "default_instruction",
        "sha256",
        "serialize",
    },
    STRANDS_DECIDER: set(STRANDS_DECIDER_OPTIONS),
    "python": set(ROUTER_KEYS),
}


def few_shot_examples(point: DecisionPoint) -> tuple[tuple[str, str], ...]:
    """Examples passed to the GLiNER model: only with ``few_shot: true`` (0.4.1).

    The ``examples`` of a point are first **control examples** (``verify``, ``doctor``).
    Injecting them into the prompt makes them circular and, measured on the reference
    workflow, lowers accuracy (28/30 → 15/30): it is therefore an explicit choice, the
    same for ``gliner`` and ``gliner-onnx``. ``fallback`` examples are never sent (it is
    not a label).
    """
    few_shot = point.router.get("few_shot", False)
    if not isinstance(few_shot, bool):
        raise ConfigError(f"routing.{point.name}.router.few_shot: boolean expected")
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
        raise ConfigError(f"{where}.threads: positive integer expected")
    return threads


def _prompt_options(spec: Mapping[str, Any], where: str) -> dict[str, Any]:
    """``task`` and ``default_instruction`` keys shared by both GLiNER routers."""
    options: dict[str, Any] = {
        "task": check_task_name(spec.get("task", DEFAULT_TASK), f"{where}.task")
    }
    if "default_instruction" in spec:
        value = spec["default_instruction"]
        if not isinstance(value, str):
            raise ConfigError(f"{where}.default_instruction: text expected")
        options["default_instruction"] = check_prompt_text(value, f"{where}.default_instruction")
    return options


def build_router(point: DecisionPoint, base_dir: Path) -> Router:
    """Instantiate the router described by ``point.router`` (``type`` + parameters).

    Args:
        point: decision point whose ``router`` key is read.
        base_dir: configuration folder (relative paths, custom modules).
    """
    spec: Mapping[str, Any] = point.router
    kind = spec.get("type", "keyword")
    where = f"routing.{point.name}.router"
    if kind not in _ALLOWED:
        raise ConfigError(f"{where}.type: unknown {kind!r} (expected: {', '.join(ROUTER_TYPES)})")
    unknown = sorted(set(spec) - _ALLOWED[kind])
    if unknown:
        raise ConfigError(f"{where}: unknown key(s) {unknown}")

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
    if kind == STRANDS_DECIDER:
        return build_strands_decider_router(spec, where, base_dir)
    examples = few_shot_examples(point)
    options = _prompt_options(spec, where)
    if kind == "gliner":
        return GlinerRouter(
            str(spec.get("model", DEFAULT_MODEL)),
            device=str(spec.get("device", "cpu")),
            threads=_threads(spec, where),
            examples=examples,
            revision=check_revision(spec.get("revision"), where),
            **options,
        )
    if "export_dir" not in spec:
        raise ConfigError(f"{where}.export_dir: required for gliner-onnx")
    export_dir = Path(spec["export_dir"])
    if not export_dir.is_absolute():
        export_dir = base_dir / export_dir
    return GlinerOnnxRouter(
        export_dir,
        model_file=str(spec.get("model_file", "model.onnx")),
        examples=examples,
        threads=_threads(spec, where),
        sha256=spec.get("sha256"),
        serialize=_serialize(spec, where),
        **options,
    )


def _serialize(spec: Mapping[str, Any], where: str) -> bool:
    value = spec.get("serialize", False)
    if not isinstance(value, bool):
        raise ConfigError(f"{where}.serialize: expected true or false")
    return value
