"""Exécutants simples et protocole commun.

Un exécutant est n'importe quel appelable ``(TaskView) -> sortie`` :

* renvoyer une valeur = succès (transition elle-même) ;
* renvoyer :class:`~petri_decide.execution.task.Outcome` = issue métier typée ;
* lever :class:`~petri_decide.errors.ExecutionError` = échec récupérable (``on_failure``).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from .._importing import import_callable
from .task import TaskView

__all__ = ["EchoExecutor", "Executor", "PythonExecutor", "import_callable"]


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


class PythonExecutor:
    """Enveloppe une fonction Python ``(TaskView) -> sortie`` désignée par son chemin.

    Args:
        callable_path: ``"module:fonction"`` de la fonction à appeler.
        base_dir: dossier cherché en premier pour le module, le temps de l'import.
    """

    def __init__(self, callable_path: str, base_dir: Path | None = None) -> None:
        self.callable_path = callable_path
        self._function = import_callable(callable_path, base_dir)

    def __call__(self, task: TaskView) -> Any:
        """Appelle la fonction."""
        return self._function(task)

    def describe(self) -> dict[str, Any]:
        """Description pour la provenance."""
        return {"type": "python", "callable": self.callable_path}
