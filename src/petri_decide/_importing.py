"""Import ciblé du code désigné par une configuration ou un export de modèle.

En 0.3.0, le dossier de la configuration (et celui d'un export GLiNER ONNX) était
ajouté **définitivement** en tête de ``sys.path`` : un fichier ``json.py`` ou
``tools.py`` placé à côté pouvait ensuite masquer un module du même nom pour tout le
processus. Désormais le dossier n'est présent que **pendant** l'import (contexte
restauré), et le runtime ONNX est chargé depuis son fichier sous un nom unique.

Rappel : une configuration (``callable``, ``output_model``, hooks...) ou un export de
modèle (``gliner_onnx.py``) **est du code exécuté** ; ne chargez que des fichiers de
confiance.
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

_PATH_LOCK = threading.RLock()


@contextmanager
def temporary_sys_path(directory: Path | str | None) -> Iterator[None]:
    """Place ``directory`` en tête de ``sys.path`` le temps du bloc, puis le retire."""
    entry = None if directory is None else str(directory)
    with _PATH_LOCK:
        added = entry is not None and entry not in sys.path
        if added:
            sys.path.insert(0, entry)  # type: ignore[arg-type]
        try:
            yield
        finally:
            if added:
                with suppress(ValueError):  # déjà retiré par le code importé
                    sys.path.remove(entry)  # type: ignore[arg-type]


def _local_origin(directory: Path, module_name: str) -> Path | None:
    top = module_name.partition(".")[0]
    for candidate in (directory / f"{top}.py", directory / top / "__init__.py"):
        if candidate.is_file():
            return candidate.parent if candidate.name == "__init__.py" else candidate
    return None


def import_module_from(module_name: str, directory: Path | str | None) -> ModuleType:
    """Importe ``module_name`` en cherchant d'abord dans ``directory`` (contexte restauré).

    Lève ``ImportError`` si un autre module du même nom est déjà chargé alors que
    ``directory`` en contient un (deux configurations avec chacune un ``tools.py``).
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
                    f"conflit de nom : le module {module_name.partition('.')[0]!r} est déjà "
                    f"chargé depuis {origin}, pas depuis {directory} ; renommez l'un des deux"
                )
    return module


def load_file_module(path: Path, prefix: str) -> ModuleType:
    """Charge le fichier ``path`` sous un nom unique (n'occupe pas un nom global).

    Le dossier du fichier est accessible pendant l'exécution du module (imports voisins).
    """
    resolved = path.resolve()
    digest = hashlib.sha256(str(resolved).encode("utf-8")).hexdigest()[:12]
    name = f"{prefix}_{digest}"
    loaded = sys.modules.get(name)
    if loaded is not None:
        return loaded
    spec = importlib.util.spec_from_file_location(name, resolved)
    if spec is None or spec.loader is None:  # pragma: no cover - fichier .py ordinaire
        raise ImportError(f"impossible de charger {resolved}")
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
    """Importe ``"paquet.module:fonction"``.

    Le dossier de la configuration est cherché en premier, **le temps de l'import**
    seulement (``sys.path`` est restauré ensuite) : un module placé à côté du fichier
    YAML est donc trouvé sans installation, sans masquer d'autres modules pour le reste
    du processus. Les imports d'un tel module doivent être faits à son chargement (en
    tête de fichier). Une configuration désigne du code exécuté : fichiers de confiance.

    Args:
        path: ``"paquet.module:fonction"``.
        base_dir: dossier cherché en premier (celui de la configuration) ; ``None`` : aucun.
    """
    module_name, sep, attribute = path.partition(":")
    if not sep or not module_name or not attribute:
        raise ConfigError(f"chemin d'appelable invalide {path!r} (attendu 'module:fonction')")
    try:
        module = import_module_from(module_name, base_dir)
    except ImportError as exc:
        raise ConfigError(f"module introuvable pour {path!r} : {exc}") from None
    target: Any = module
    for part in attribute.split("."):
        target = getattr(target, part, None)
        if target is None:
            raise ConfigError(f"attribut introuvable pour {path!r}")
    if not callable(target):
        raise ConfigError(f"{path!r} n'est pas appelable")
    return cast(Callable[..., Any], target)


def declared_code_path(value: object, where: str) -> str:
    """Valide un chemin ``module:attribut`` de code maison déclaré (détecteur, routeur).

    Refuse un module de la bibliothèque standard : un détecteur reçoit le texte brut de
    la demande, ``os:system`` ou ``subprocess:getoutput`` en feraient une exécution de
    commande. Le code maison vient d'un module maison (à côté de la configuration ou
    installé), jamais d'un module système détourné.
    """
    if not isinstance(value, str):
        raise ConfigError(f"{where} : chemin 'module:Classe' ou 'module:fonction' attendu")
    module_name, sep, attribute = value.partition(":")
    if not sep or not module_name or not attribute:
        raise ConfigError(
            f"{where} : chemin 'module:Classe' ou 'module:fonction' attendu (reçu {value!r})"
        )
    top = module_name.partition(".")[0]
    if top in sys.stdlib_module_names:
        raise ConfigError(
            f"{where} : {value!r} vient de la bibliothèque standard ({top!r}) ; un détecteur "
            "ou un routeur maison doit être défini dans votre propre module"
        )
    return value
