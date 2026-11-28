"""Reading of configuration files: JSON or YAML, duplicate keys refused."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..errors import ConfigError

__all__ = [
    "read_config_file",
]


class _DuplicateKeyError(ValueError):
    """Key present twice in the same object (the second one overwrote the first)."""


def _unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    data: dict[str, Any] = {}
    for key, value in pairs:
        if key in data:
            raise _DuplicateKeyError(
                f"duplicate key {key!r} in the same JSON object (the second would overwrite "
                "the first)"
            )
        data[key] = value
    return data


_LOADERS: dict[int, Any] = {}


def _unique_key_loader(yaml: Any) -> Any:
    """``SafeLoader`` that refuses a duplicate key in the same mapping (except ``<<`` merge)."""
    cached = _LOADERS.get(id(yaml))
    if cached is not None:
        return cached

    class UniqueKeyLoader(yaml.SafeLoader):  # type: ignore[misc]
        pass

    def construct_mapping(loader: Any, node: Any, deep: bool = False) -> Any:
        seen: dict[Any, Any] = {}
        for key_node, _ in node.value:
            if key_node.tag == "tag:yaml.org,2002:merge":
                continue
            key = loader.construct_object(key_node, deep=True)
            try:
                first = seen.get(key)
            except TypeError:  # unhashable key: refused later by PyYAML
                continue
            mark = key_node.start_mark
            if first is not None:
                raise _DuplicateKeyError(
                    f"duplicate key {key!r} (line {mark.line + 1}, column {mark.column + 1}; "
                    f"first occurrence line {first.line + 1}): the second would overwrite "
                    "the first"
                )
            seen[key] = mark
        return yaml.SafeLoader.construct_mapping(loader, node, deep=deep)

    UniqueKeyLoader.add_constructor(
        yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, construct_mapping
    )
    _LOADERS[id(yaml)] = UniqueKeyLoader
    return UniqueKeyLoader


def read_config_file(path: str | Path) -> dict[str, Any]:
    """Read a JSON or YAML file and return the raw dictionary.

    Args:
        path: ``.json``, ``.yaml`` or ``.yml`` file.
    """
    path = Path(path)
    if not path.exists():
        raise ConfigError(f"file not found: {path}")
    text = path.read_text(encoding="utf-8")
    suffix = path.suffix.lower()
    if suffix == ".json":
        try:
            data = json.loads(text, object_pairs_hook=_unique_pairs)
        except _DuplicateKeyError as exc:
            raise ConfigError(f"{path}: {exc}") from None
        except json.JSONDecodeError as exc:
            raise ConfigError(
                f"{path}: invalid JSON line {exc.lineno}, column {exc.colno}"
            ) from None
    elif suffix in (".yaml", ".yml"):
        try:
            import yaml
        except ImportError:
            raise ConfigError(
                "YAML files require PyYAML (a petri-decide dependency, missing from this "
                "environment): pip install pyyaml"
            ) from None
        try:
            # SafeLoader subclass: no Python object construction.
            data = yaml.load(text, Loader=_unique_key_loader(yaml))
        except _DuplicateKeyError as exc:
            raise ConfigError(f"{path}: {exc}") from None
        except yaml.YAMLError as exc:
            mark = getattr(exc, "problem_mark", None)
            where = f", line {mark.line + 1}, column {mark.column + 1}" if mark else ""
            raise ConfigError(f"{path}: invalid YAML ({exc.__class__.__name__}{where})") from None
    else:
        raise ConfigError(f"{path}: unsupported extension (expected .json, .yaml, .yml)")
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: the root must be an object")
    return data
