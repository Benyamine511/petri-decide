"""Build the executors declared in the ``executors`` key of the configuration."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ..errors import ConfigError
from .builtin import EchoExecutor, Executor, PythonExecutor, import_callable

__all__ = [
    "EXECUTOR_TYPES",
    "build_executor",
]

EXECUTOR_TYPES = ("echo", "openai", "pydantic-ai", "python")

# Names shared by both LLM executors (0.4); the old names remain aliases.
_LLM_KEYS = {
    "type",
    "egress_guard",
    "allow_insecure_http",
    "model",
    "base_url",
    "api_key_env",
    "instructions",
    "system",
    "output_type",
    "output_model",
    "temperature",
    "max_tokens",
    "timeout",
    "settings",
}

_ALLOWED: dict[str, set[str]] = {
    "echo": {"type"},
    "python": {"type", "callable", "egress_guard"},
    "openai": _LLM_KEYS | {"extra_body", "json_mode", "headers"},
    "pydantic-ai": set(_LLM_KEYS),
}


def _number(spec: Mapping[str, Any], key: str, where: str, default: Any = None) -> Any:
    """Optional number from the configuration (clear ``ConfigError`` otherwise)."""
    value = spec.get(key, default)
    if value is None:
        return None
    if isinstance(value, str):  # "30" was accepted in 0.3.0 (float())
        try:
            number = float(value)
        except ValueError:
            pass
        else:
            return int(number) if number.is_integer() and key == "max_tokens" else number
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ConfigError(f"{where}.{key}: number expected (got {value!r})")
    return value


def _mapping(spec: Mapping[str, Any], key: str, where: str) -> Mapping[str, Any] | None:
    value = spec.get(key)
    if value is not None and not isinstance(value, Mapping):
        raise ConfigError(f"{where}.{key}: mapping expected")
    return value


def _model_class(path: Any, where: str, base_dir: Path) -> Any:
    if path is None:
        return None
    if not isinstance(path, str):
        raise ConfigError(f"{where}: 'module:Class' path expected")
    return import_callable(path, base_dir)


def build_executor(name: str, spec: Mapping[str, Any], base_dir: Path) -> Executor:
    """Instantiate the executor ``name`` described by ``spec``.

    Args:
        name: executor name (for error messages).
        spec: entry of the ``executors`` key (``type`` + parameters).
        base_dir: configuration folder (custom modules).
    """
    where = f"executors.{name}"
    kind = spec.get("type")
    if kind not in _ALLOWED:
        raise ConfigError(f"{where}.type: unknown {kind!r} (expected: {', '.join(EXECUTOR_TYPES)})")
    unknown = sorted(set(spec) - _ALLOWED[kind])
    if unknown:
        raise ConfigError(f"{where}: unknown key(s) {unknown}")

    if kind == "echo":
        return EchoExecutor()
    if kind == "python":
        if "callable" not in spec:
            raise ConfigError(f"{where}.callable: required ('module:function')")
        guard = spec.get("egress_guard", True)
        if not isinstance(guard, bool):
            raise ConfigError(f"{where}.egress_guard: true or false expected")
        return PythonExecutor(str(spec["callable"]), base_dir, egress_guard=guard)
    if "model" not in spec:
        raise ConfigError(f"{where}.model: required")

    common = _llm_options(spec, where, base_dir)
    if kind == "openai":
        from .openai_compat import OpenAICompatible

        if "settings" in spec and "extra_body" in spec:
            raise ConfigError(f"{where}: settings and extra_body designate the same setting")
        settings = _mapping(spec, "settings", where) or _mapping(spec, "extra_body", where)
        try:
            return OpenAICompatible(
                str(spec["model"]),
                base_url=str(spec.get("base_url", "http://localhost:11434/v1")),
                settings=settings,
                temperature=_number(spec, "temperature", where, 0.0),
                json_mode=bool(spec.get("json_mode", False)),
                headers=spec.get("headers"),
                **common,
            )
        except (TypeError, ValueError) as exc:
            raise ConfigError(f"{where}: {exc}") from None

    from .pydantic_ai import PydanticAIExecutor

    try:
        return PydanticAIExecutor(
            str(spec["model"]),
            base_url=spec.get("base_url"),
            temperature=_number(spec, "temperature", where),
            settings=_mapping(spec, "settings", where),
            **common,
        )
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"{where}: {exc}") from None


def _llm_options(spec: Mapping[str, Any], where: str, base_dir: Path) -> dict[str, Any]:
    """Options shared by the LLM executors, old names (aliases) included."""
    for name, old in (("instructions", "system"), ("output_type", "output_model")):
        if name in spec and old in spec:
            raise ConfigError(f"{where}: {name} and {old} designate the same setting")
    output_key = "output_type" if "output_type" in spec else "output_model"
    options: dict[str, Any] = {
        "api_key_env": spec.get("api_key_env"),
        "instructions": spec.get("instructions", spec.get("system")),
        "output_type": _model_class(spec.get(output_key), f"{where}.{output_key}", base_dir),
        "max_tokens": _number(spec, "max_tokens", where),
    }
    for flag in ("egress_guard", "allow_insecure_http"):
        if flag in spec:
            if not isinstance(spec[flag], bool):
                raise ConfigError(f"{where}.{flag}: true or false expected")
            options[flag] = spec[flag]
    if "timeout" in spec:  # null = no deadline; absent = default (60 s)
        options["timeout"] = _number(spec, "timeout", where)
    return options
