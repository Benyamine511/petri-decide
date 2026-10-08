"""Stockage des checkpoints de runs.

Le **marquage** du réseau, plus les données de la tâche, constitue l'état complet
d'un run : c'est exactement ce que l'on sauvegarde après chaque pas. Un run
interrompu (crash, redémarrage) reprend au dernier pas validé avec
``Orchestrator.resume(run_id)``.

Sémantique *au moins une fois* : le pas en cours au moment du crash est rejoué ;
un exécutant qui produit un effet de bord externe doit donc être idempotent.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import threading
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from ..errors import CheckpointError

_RUN_ID = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")


def check_run_id(run_id: str) -> str:
    """Valide un identifiant de run (sûr comme nom de fichier)."""
    if not _RUN_ID.match(run_id):
        raise CheckpointError(f"identifiant de run invalide : {run_id!r}")
    return run_id


@runtime_checkable
class CheckpointStore(Protocol):
    """Contrat d'un stockage de checkpoints."""

    def save(self, run_id: str, state: dict[str, Any]) -> None:
        """Enregistre (ou remplace) l'état du run."""
        ...

    def load(self, run_id: str) -> dict[str, Any] | None:
        """État du run, ou ``None`` s'il est inconnu."""
        ...

    def delete(self, run_id: str) -> None:
        """Supprime l'état du run (sans erreur s'il n'existe pas)."""
        ...

    def list_runs(self) -> list[str]:
        """Identifiants des runs enregistrés."""
        ...


class MemoryCheckpointStore:
    """Checkpoints en mémoire (tests)."""

    def __init__(self) -> None:
        self._states: dict[str, str] = {}
        self._lock = threading.Lock()

    def save(self, run_id: str, state: dict[str, Any]) -> None:
        """Copie profonde via JSON : l'état stocké ne bouge plus ensuite."""
        payload = json.dumps(state)
        with self._lock:
            self._states[check_run_id(run_id)] = payload

    def load(self, run_id: str) -> dict[str, Any] | None:
        """Relit l'état."""
        with self._lock:
            payload = self._states.get(check_run_id(run_id))
        return None if payload is None else dict(json.loads(payload))

    def delete(self, run_id: str) -> None:
        """Supprime l'état."""
        with self._lock:
            self._states.pop(check_run_id(run_id), None)

    def list_runs(self) -> list[str]:
        """Identifiants triés."""
        with self._lock:
            return sorted(self._states)


class FileCheckpointStore:
    """Un fichier JSON par run, écrit de façon atomique (fichier temporaire puis renommage)."""

    def __init__(self, directory: str | Path) -> None:
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)

    def _path(self, run_id: str) -> Path:
        return self.directory / f"{check_run_id(run_id)}.json"

    def save(self, run_id: str, state: dict[str, Any]) -> None:
        """Écrit l'état sans jamais laisser un fichier à moitié écrit."""
        target = self._path(run_id)
        handle, temporary = tempfile.mkstemp(dir=self.directory, prefix=".tmp-", suffix=".json")
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as stream:
                json.dump(state, stream, ensure_ascii=False)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, target)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise

    def load(self, run_id: str) -> dict[str, Any] | None:
        """Relit l'état ; lève :class:`CheckpointError` si le fichier est illisible."""
        path = self._path(run_id)
        if not path.exists():
            return None
        try:
            return dict(json.loads(path.read_text(encoding="utf-8")))
        except (json.JSONDecodeError, OSError) as exc:
            raise CheckpointError(
                f"checkpoint illisible pour {run_id!r} : {type(exc).__name__}"
            ) from None

    def delete(self, run_id: str) -> None:
        """Supprime le fichier du run."""
        self._path(run_id).unlink(missing_ok=True)

    def list_runs(self) -> list[str]:
        """Identifiants triés."""
        return sorted(
            p.stem for p in self.directory.glob("*.json") if not p.name.startswith(".tmp-")
        )
