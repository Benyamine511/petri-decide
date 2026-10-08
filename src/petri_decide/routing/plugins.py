"""Détecteurs et routeurs **maison** déclarés dans la configuration.

En 0.4.0, un détecteur maison ne pouvait être fourni que par l'API Python
(``Orchestrator(detectors={...})``) : la CLI refusait un workflow qui y faisait
référence. Désormais :

.. code-block:: yaml

    detectors:
      pii_gliner: {class: "mes_detecteurs:GlinerPii", options: {seuil: 0.4}}
      iban:       {callable: "mes_detecteurs:contient_iban"}
    routing:
      detectors: [pii, pii_gliner, iban]
      router: {type: python, class: "mes_routeurs:MonRouteur", options: {...}}

* ``class`` : appelée une fois avec ``options`` (arguments nommés) ; l'instance est le
  détecteur (``texte -> bool``) ou le routeur (méthode ``probabilities``) ;
* ``callable`` (détecteurs seulement) : la fonction est le détecteur, sans options.

Sécurité : seul le code **déclaré** est importé, au chargement, par l'import ciblé des
exécutants ``python`` et des hooks (dossier de la configuration présent dans
``sys.path`` le temps de l'import seulement, conflit de nom refusé). Un module de la
bibliothèque standard est refusé (un détecteur reçoit le texte brut : ``os:system``
en ferait une exécution de commande). Un checkpoint n'importe toujours aucun code. Une
configuration qui déclare du code reste du code exécuté : fichiers de confiance.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Any

from .._importing import declared_code_path, import_callable
from ..errors import ConfigError
from .detectors import Detector

DETECTOR_KEYS = frozenset({"class", "callable", "options", "type"})
DETECTOR_TYPES = ("gliner-entities",)
"""Built-in detector types declared with ``type`` (0.5.0)."""
ROUTER_KEYS = frozenset({"type", "class", "options"})


def _options(spec: Mapping[str, Any], where: str) -> Mapping[str, Any]:
    options = spec.get("options", {})
    if not isinstance(options, Mapping):
        raise ConfigError(f"{where}.options : objet attendu (arguments nommés)")
    return MappingProxyType(dict(options))


def parse_detector_spec(spec: Any, where: str) -> Mapping[str, Any]:
    """Valide la déclaration d'un détecteur maison (structure seulement, sans import)."""
    if not isinstance(spec, Mapping):
        raise ConfigError(
            f"{where} : objet attendu, {{class: 'module:Classe', options: {{...}}}} "
            "ou {callable: 'module:fonction'}"
        )
    unknown = sorted(set(spec) - DETECTOR_KEYS)
    if unknown:
        raise ConfigError(f"{where} : clé(s) inconnue(s) {unknown}")
    if "type" in spec:
        return _parse_typed_detector(spec, where)
    kinds = [key for key in ("class", "callable") if key in spec]
    if not kinds:
        raise ConfigError(f"{where} : class ou callable obligatoire")
    if len(kinds) > 1:
        raise ConfigError(f"{where} : un seul de class ou callable")
    kind = kinds[0]
    path = declared_code_path(spec[kind], f"{where}.{kind}")
    if kind == "callable" and "options" in spec:
        raise ConfigError(f"{where}.options : réservé à class (une fonction n'a pas d'options)")
    parsed: dict[str, Any] = {kind: path}
    if kind == "class":
        parsed["options"] = _options(spec, where)
    return MappingProxyType(parsed)


def _parse_typed_detector(spec: Mapping[str, Any], where: str) -> Mapping[str, Any]:
    """``{type: gliner-entities, options: {...}}``: options checked now, model loaded later."""
    from .entities import check_options

    kind = spec["type"]
    if kind not in DETECTOR_TYPES:
        raise ConfigError(
            f"{where}.type : {kind!r} unknown (built-in types: {', '.join(DETECTOR_TYPES)})"
        )
    extra = sorted(set(spec) - {"type", "options"})
    if extra:
        raise ConfigError(f"{where} : {extra} cannot be combined with type")
    options = _options(spec, where)
    check_options(where.removeprefix("detectors."), options)
    return MappingProxyType({"type": kind, "options": options})


def _instantiate(path: str, options: Mapping[str, Any], base_dir: Path, where: str) -> Any:
    factory = import_callable(path, base_dir)
    try:
        return factory(**dict(options))
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"{where} : construction impossible de {path!r} ({exc})") from None


def build_detector(name: str, spec: Mapping[str, Any], base_dir: Path) -> Detector:
    """Importe et construit le détecteur maison ``name`` (spécification déjà validée)."""
    where = f"detectors.{name}"
    if spec.get("type") == "gliner-entities":
        from .entities import build_entities_detector

        return build_entities_detector(name, spec.get("options", {}))
    if "callable" in spec:
        return import_callable(str(spec["callable"]), base_dir)
    detector = _instantiate(str(spec["class"]), spec.get("options", {}), base_dir, where)
    if not callable(detector):
        raise ConfigError(f"{where} : l'instance de {spec['class']!r} n'est pas appelable")
    return detector  # type: ignore[no-any-return]


def build_python_router(spec: Mapping[str, Any], base_dir: Path, where: str) -> Any:
    """Routeur ``{type: python, class: 'module:Classe', options: {...}}``."""
    if "class" not in spec:
        raise ConfigError(f"{where}.class : obligatoire pour type: python ('module:Classe')")
    path = declared_code_path(spec["class"], f"{where}.class")
    router = _instantiate(path, _options(spec, where), base_dir, where)
    if not callable(getattr(router, "probabilities", None)):
        raise ConfigError(
            f"{where} : l'instance de {path!r} n'a pas de méthode "
            "probabilities(text, labels, instruction)"
        )
    return router
