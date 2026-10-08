"""Exécutants simples et protocole commun.

Un exécutant est n'importe quel appelable ``(TaskView) -> sortie`` :

* renvoyer une valeur = succès (transition elle-même) ;
* renvoyer :class:`~petri_decide.execution.task.Outcome` = issue métier typée ;
* lever :class:`~petri_decide.errors.ExecutionError` = échec récupérable (``on_failure``).
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol, cast, runtime_checkable

from .._importing import import_module_from
from ..errors import ConfigError
from .task import TaskView


@runtime_checkable
class Executor(Protocol):
    """Contrat d'un exécutant."""

    def __call__(self, task: TaskView) -> Any:
        """Traite la tâche et renvoie sa sortie (ou un ``Outcome``)."""
        ...


class EchoExecutor:
    """Renvoie le texte de la demande : pour les essais à blanc et les tests."""

    def __call__(self, task: TaskView) -> Any:
        """Renvoie ``task.text``."""
        return task.text

    def describe(self) -> dict[str, Any]:
        """Description pour la provenance."""
        return {"type": "echo"}


def import_callable(path: str, base_dir: Path | None = None) -> Callable[..., Any]:
    """Importe ``"paquet.module:fonction"``.

    Le dossier de la configuration est cherché en premier, **le temps de l'import**
    seulement (``sys.path`` est restauré ensuite) : un module placé à côté du fichier
    YAML est donc trouvé sans installation, sans masquer d'autres modules pour le reste
    du processus. Les imports d'un tel module doivent être faits à son chargement (en
    tête de fichier). Une configuration désigne du code exécuté : fichiers de confiance.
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


class PythonExecutor:
    """Enveloppe une fonction Python ``(TaskView) -> sortie`` désignée par son chemin."""

    def __init__(self, callable_path: str, base_dir: Path | None = None) -> None:
        self.callable_path = callable_path
        self._function = import_callable(callable_path, base_dir)

    def __call__(self, task: TaskView) -> Any:
        """Appelle la fonction."""
        return self._function(task)

    def describe(self) -> dict[str, Any]:
        """Description pour la provenance."""
        return {"type": "python", "callable": self.callable_path}
