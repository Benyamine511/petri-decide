"""Construction des exécutants déclarés dans la clé ``executors`` de la configuration."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ..errors import ConfigError
from .builtin import EchoExecutor, Executor, PythonExecutor, import_callable

EXECUTOR_TYPES = ("echo", "openai", "pydantic-ai", "python")

_ALLOWED: dict[str, set[str]] = {
    "echo": {"type"},
    "python": {"type", "callable"},
    "openai": {
        "type",
        "model",
        "base_url",
        "api_key_env",
        "system",
        "output_model",
        "temperature",
        "max_tokens",
        "extra_body",
        "timeout",
        "json_mode",
        "headers",
    },
    "pydantic-ai": {
        "type",
        "model",
        "base_url",
        "api_key_env",
        "output_type",
        "instructions",
        "temperature",
        "max_tokens",
        "timeout",
        "settings",
    },
}


def _number(spec: Mapping[str, Any], key: str, where: str, default: Any = None) -> Any:
    """Nombre optionnel de la configuration (``ConfigError`` claire sinon)."""
    value = spec.get(key, default)
    if value is None:
        return None
    if isinstance(value, str):  # « "30" » était accepté avant 0.3.1 (float())
        try:
            number = float(value)
        except ValueError:
            pass
        else:
            return int(number) if number.is_integer() and key == "max_tokens" else number
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ConfigError(f"{where}.{key} : nombre attendu (reçu {value!r})")
    return value


def _mapping(spec: Mapping[str, Any], key: str, where: str) -> Mapping[str, Any] | None:
    value = spec.get(key)
    if value is not None and not isinstance(value, Mapping):
        raise ConfigError(f"{where}.{key} : dictionnaire attendu")
    return value


def _model_class(path: Any, where: str, base_dir: Path) -> Any:
    if path is None:
        return None
    if not isinstance(path, str):
        raise ConfigError(f"{where} : chemin 'module:Classe' attendu")
    return import_callable(path, base_dir)


def build_executor(name: str, spec: Mapping[str, Any], base_dir: Path) -> Executor:
    """Instancie l'exécutant ``name`` décrit par ``spec``."""
    where = f"executors.{name}"
    kind = spec.get("type")
    if kind not in _ALLOWED:
        raise ConfigError(
            f"{where}.type : {kind!r} inconnu (attendu : {', '.join(EXECUTOR_TYPES)})"
        )
    unknown = sorted(set(spec) - _ALLOWED[kind])
    if unknown:
        raise ConfigError(f"{where} : clé(s) inconnue(s) {unknown}")

    if kind == "echo":
        return EchoExecutor()
    if kind == "python":
        if "callable" not in spec:
            raise ConfigError(f"{where}.callable : obligatoire ('module:fonction')")
        return PythonExecutor(str(spec["callable"]), base_dir)
    if "model" not in spec:
        raise ConfigError(f"{where}.model : obligatoire")

    if kind == "openai":
        from .openai_compat import OpenAICompatible

        try:
            return OpenAICompatible(
                str(spec["model"]),
                base_url=str(spec.get("base_url", "http://localhost:11434/v1")),
                api_key_env=spec.get("api_key_env"),
                system=spec.get("system"),
                output_model=_model_class(
                    spec.get("output_model"), f"{where}.output_model", base_dir
                ),
                temperature=_number(spec, "temperature", where, 0.0),
                max_tokens=_number(spec, "max_tokens", where),
                extra_body=_mapping(spec, "extra_body", where),
                timeout=float(_number(spec, "timeout", where, 60.0)),
                json_mode=bool(spec.get("json_mode", False)),
                headers=spec.get("headers"),
            )
        except (TypeError, ValueError) as exc:
            raise ConfigError(f"{where} : {exc}") from None

    from .pydantic_ai import PydanticAIExecutor

    output_type = _model_class(spec.get("output_type"), f"{where}.output_type", base_dir) or str
    try:
        return PydanticAIExecutor(
            str(spec["model"]),
            base_url=spec.get("base_url"),
            api_key_env=spec.get("api_key_env"),
            output_type=output_type,
            instructions=spec.get("instructions"),
            temperature=_number(spec, "temperature", where),
            max_tokens=_number(spec, "max_tokens", where),
            timeout=_number(spec, "timeout", where),
            settings=_mapping(spec, "settings", where),
        )
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"{where} : {exc}") from None
