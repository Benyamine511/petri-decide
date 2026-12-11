"""**Custom** detectors and routers declared in the configuration.

In 0.4.0, a custom detector could only be provided through the Python API
(``Orchestrator(detectors={...})``): the CLI refused a workflow that referred to one.
Now:

.. code-block:: yaml

    detectors:
      pii_gliner: {class: "my_detectors:GlinerPii", options: {threshold: 0.4}}
      iban:       {callable: "my_detectors:contains_iban"}
      pii_ner:    {type: gliner-entities}          # built-in type (0.5.0)
    routing:
      detectors: [pii, pii_gliner, iban, pii_ner]
      router: {type: python, class: "my_routers:MyRouter", options: {...}}

* ``class``: called once with ``options`` (keyword arguments); the instance is the
  detector (``text -> bool``) or the router (``probabilities`` method);
* ``callable`` (detectors only): the function is the detector, without options;
* ``type`` (detectors only): a built-in detector type, see
  :mod:`petri_decide.routing.entities`.

Security: only **declared** code is imported, at load time, by the targeted import of
``python`` executors and hooks (the configuration folder is on ``sys.path`` during the
import only, name conflicts refused). A standard-library module is refused (a detector
receives the raw text: ``os:system`` would turn it into a command execution). A
checkpoint never imports any code. A configuration that declares code is still executed
code: trusted files only.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Any

from .._importing import declared_code_path, import_callable
from ..errors import ConfigError
from .detectors import Detector

__all__ = [
    "DETECTOR_KEYS",
    "DETECTOR_TYPES",
    "ROUTER_KEYS",
    "build_detector",
    "build_python_router",
    "parse_detector_spec",
]

DETECTOR_KEYS = frozenset({"class", "callable", "options", "type"})
DETECTOR_TYPES = ("gliner-entities", "token-pii")
"""Built-in detector types declared with ``type`` (0.5.0)."""
ROUTER_KEYS = frozenset({"type", "class", "options"})


def _options(spec: Mapping[str, Any], where: str) -> Mapping[str, Any]:
    options = spec.get("options", {})
    if not isinstance(options, Mapping):
        raise ConfigError(f"{where}.options: object expected (keyword arguments)")
    return MappingProxyType(dict(options))


def parse_detector_spec(spec: Any, where: str) -> Mapping[str, Any]:
    """Validate the declaration of a custom detector (structure only, no import)."""
    if not isinstance(spec, Mapping):
        raise ConfigError(
            f"{where}: object expected, {{class: 'module:Class', options: {{...}}}}, "
            "{callable: 'module:function'} or {type: gliner-entities}"
        )
    unknown = sorted(set(spec) - DETECTOR_KEYS)
    if unknown:
        raise ConfigError(f"{where}: unknown key(s) {unknown}")
    if "type" in spec:
        return _parse_typed_detector(spec, where)
    kinds = [key for key in ("class", "callable") if key in spec]
    if not kinds:
        raise ConfigError(f"{where}: class, callable or type required")
    if len(kinds) > 1:
        raise ConfigError(f"{where}: only one of class or callable")
    kind = kinds[0]
    path = declared_code_path(spec[kind], f"{where}.{kind}")
    if kind == "callable" and "options" in spec:
        raise ConfigError(f"{where}.options: reserved for class (a function has no options)")
    parsed: dict[str, Any] = {kind: path}
    if kind == "class":
        parsed["options"] = _options(spec, where)
    return MappingProxyType(parsed)


def _parse_typed_detector(spec: Mapping[str, Any], where: str) -> Mapping[str, Any]:
    """``{type: gliner-entities|token-pii, options: {...}}``: options checked now, model later."""
    from . import entities, token_pii

    kind = spec["type"]
    if kind not in DETECTOR_TYPES:
        raise ConfigError(
            f"{where}.type: {kind!r} unknown (built-in types: {', '.join(DETECTOR_TYPES)})"
        )
    extra = sorted(set(spec) - {"type", "options"})
    if extra:
        raise ConfigError(f"{where}: {extra} cannot be combined with type")
    options = _options(spec, where)
    checker = token_pii.check_options if kind == "token-pii" else entities.check_options
    checker(where.removeprefix("detectors."), options)
    return MappingProxyType({"type": kind, "options": options})


def _instantiate(path: str, options: Mapping[str, Any], base_dir: Path, where: str) -> Any:
    factory = import_callable(path, base_dir)
    try:
        return factory(**dict(options))
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"{where}: cannot build {path!r} ({exc})") from None


def build_detector(name: str, spec: Mapping[str, Any], base_dir: Path) -> Detector:
    """Import and build the custom detector ``name`` (specification already validated)."""
    where = f"detectors.{name}"
    if spec.get("type") == "gliner-entities":
        from .entities import build_entities_detector

        return build_entities_detector(name, spec.get("options", {}))
    if spec.get("type") == "token-pii":
        from .token_pii import build_token_pii_detector

        return build_token_pii_detector(name, spec.get("options", {}), base_dir)
    if "callable" in spec:
        return import_callable(str(spec["callable"]), base_dir)
    detector = _instantiate(str(spec["class"]), spec.get("options", {}), base_dir, where)
    if not callable(detector):
        raise ConfigError(f"{where}: the instance of {spec['class']!r} is not callable")
    return detector  # type: ignore[no-any-return]


def build_python_router(spec: Mapping[str, Any], base_dir: Path, where: str) -> Any:
    """Router ``{type: python, class: 'module:Class', options: {...}}``."""
    if "class" not in spec:
        raise ConfigError(f"{where}.class: required for type: python ('module:Class')")
    path = declared_code_path(spec["class"], f"{where}.class")
    router = _instantiate(path, _options(spec, where), base_dir, where)
    if not callable(getattr(router, "probabilities", None)):
        raise ConfigError(
            f"{where}: the instance of {path!r} has no method "
            "probabilities(text, labels, instruction)"
        )
    return router
