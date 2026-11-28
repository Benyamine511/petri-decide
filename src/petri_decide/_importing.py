"""Targeted import of the code designated by a configuration or a model export.

In 0.3.0, the configuration folder (and that of a GLiNER ONNX export) was added
**permanently** at the head of ``sys.path``: a ``json.py`` or ``tools.py`` file placed
next to it could then shadow a module of the same name for the whole process. Now the
folder is present only **during** the import (context restored), and the ONNX runtime
is loaded from its file under a unique name.

Reminder: a configuration (``callable``, ``output_model``, hooks...) or a model export
(``gliner_onnx.py``) **is executed code**; only load trusted files.
"""

from __future__ import annotations

import hashlib
import importlib
import importlib.util
import sys
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from types import ModuleType
from typing import Any, cast

from .errors import ConfigError

__all__ = [
    "declared_code_path",
    "import_callable",
    "import_module_from",
    "load_file_module",
    "temporary_sys_path",
]

_PATH_LOCK = threading.RLock()


@contextmanager
def temporary_sys_path(directory: Path | str | None) -> Iterator[None]:
    """Put ``directory`` at the head of ``sys.path`` for the block, then remove it."""
    entry = None if directory is None else str(directory)
    with _PATH_LOCK:
        added = entry is not None and entry not in sys.path
        if added:
            sys.path.insert(0, entry)  # type: ignore[arg-type]
        try:
            yield
        finally:
            if added:
                with suppress(ValueError):  # already removed by the imported code
                    sys.path.remove(entry)  # type: ignore[arg-type]


def _local_origin(directory: Path, module_name: str) -> Path | None:
    top = module_name.partition(".")[0]
    for candidate in (directory / f"{top}.py", directory / top / "__init__.py"):
        if candidate.is_file():
            return candidate.parent if candidate.name == "__init__.py" else candidate
    return None


def import_module_from(module_name: str, directory: Path | str | None) -> ModuleType:
    """Import ``module_name``, searching ``directory`` first (context restored).

    Raises ``ImportError`` if another module of the same name is already loaded while
    ``directory`` contains one (two configurations each with a ``tools.py``).
    """
    with temporary_sys_path(directory):
        module = importlib.import_module(module_name)
    if directory is not None:
        local = _local_origin(Path(directory), module_name)
        top = sys.modules.get(module_name.partition(".")[0])
        origin = getattr(top, "__file__", None)
        if local is not None and origin is not None:
            loaded = Path(origin).resolve()
            target = local.resolve()
            if loaded != target and target not in loaded.parents:
                raise ImportError(
                    f"name conflict: module {module_name.partition('.')[0]!r} is already "
                    f"loaded from {origin}, not from {directory}; rename one of them"
                )
    return module


def load_file_module(path: Path, prefix: str) -> ModuleType:
    """Load the file ``path`` under a unique name (does not take a global name).

    The file's folder is reachable while the module runs (neighbouring imports).
    """
    resolved = path.resolve()
    digest = hashlib.sha256(str(resolved).encode("utf-8")).hexdigest()[:12]
    name = f"{prefix}_{digest}"
    loaded = sys.modules.get(name)
    if loaded is not None:
        return loaded
    spec = importlib.util.spec_from_file_location(name, resolved)
    if spec is None or spec.loader is None:  # pragma: no cover - ordinary .py file
        raise ImportError(f"cannot load {resolved}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        with temporary_sys_path(resolved.parent):
            spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    return module


def import_callable(path: str, base_dir: Path | None = None) -> Callable[..., Any]:
    """Import ``"package.module:function"``.

    The configuration folder is searched first, **during the import** only (``sys.path``
    is restored afterwards): a module placed next to the YAML file is thus found without
    installation, without shadowing other modules for the rest of the process. The
    imports of such a module must happen when it loads (at the top of the file). A
    configuration designates executed code: trusted files only.

    Args:
        path: ``"package.module:function"``.
        base_dir: folder searched first (the configuration's); ``None``: none.
    """
    module_name, sep, attribute = path.partition(":")
    if not sep or not module_name or not attribute:
        raise ConfigError(f"invalid callable path {path!r} (expected 'module:function')")
    try:
        module = import_module_from(module_name, base_dir)
    except ImportError as exc:
        raise ConfigError(f"module not found for {path!r}: {exc}") from None
    target: Any = module
    for part in attribute.split("."):
        target = getattr(target, part, None)
        if target is None:
            raise ConfigError(f"attribute not found for {path!r}")
    if not callable(target):
        raise ConfigError(f"{path!r} is not callable")
    return cast(Callable[..., Any], target)


def declared_code_path(value: object, where: str) -> str:
    """Validate a ``module:attribute`` path of declared custom code (detector, router).

    Refuses a standard-library module: a detector receives the raw request text,
    ``os:system`` or ``subprocess:getoutput`` would turn it into a command execution.
    Custom code comes from a custom module (next to the configuration or installed),
    never from a hijacked system module.
    """
    if not isinstance(value, str):
        raise ConfigError(f"{where}: 'module:Class' or 'module:function' path expected")
    module_name, sep, attribute = value.partition(":")
    if not sep or not module_name or not attribute:
        raise ConfigError(
            f"{where}: 'module:Class' or 'module:function' path expected (got {value!r})"
        )
    top = module_name.partition(".")[0]
    if top in sys.stdlib_module_names:
        raise ConfigError(
            f"{where}: {value!r} comes from the standard library ({top!r}); a custom "
            "detector or router must be defined in your own module"
        )
    return value
