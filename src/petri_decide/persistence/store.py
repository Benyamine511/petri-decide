"""Stockage des checkpoints de runs.

Le **marquage** du réseau, plus les données de la tâche, constitue l'état complet
d'un run : c'est exactement ce que l'on sauvegarde après chaque pas. Un run
interrompu (crash, redémarrage) reprend au dernier pas validé avec
``Orchestrator.resume(run_id)``.

Sémantique *au moins une fois* : le pas en cours au moment du crash est rejoué ;
un exécutant qui produit un effet de bord externe doit donc être idempotent.

**Exclusivité.** Un même ``run_id`` ne s'exécute qu'une fois à la fois : l'orchestrateur
le *réserve* (``claim``) avant tout traitement et le libère (``release``) à la fin.
``FileCheckpointStore`` utilise un verrou de fichier du système (``<run_id>.lock``),
libéré automatiquement par le système si le processus meurt : pas de verrou orphelin
après un crash, la reprise reste possible. Un stockage maison peut implémenter
``claim``/``release`` (:class:`SupportsClaims`) pour une exclusivité entre machines ;
sinon, l'exclusivité est garantie dans le processus seulement.
"""

from __future__ import annotations

import contextlib
import importlib
import json
import math
import os
import re
import socket
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import IO, Any, Protocol, runtime_checkable

from .._fs import fsync_directory
from ..errors import CheckpointError, RunLockedError

# Plateforme lue à l'exécution (et non à l'import) : les tests simulent Windows en
# remplaçant ce drapeau et le module ``msvcrt``.
_WINDOWS = sys.platform == "win32"
# Octet verrouillé sous Windows : loin du contenu, pour que les autres processus puissent
# lire le détenteur (msvcrt.locking interdit la lecture de la zone verrouillée).
_LOCK_OFFSET = 1 << 30
_REPLACE_ATTEMPTS = 5

_RUN_ID = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")
# Noms de périphériques réservés par Windows, même suivis d'une extension (CON.json...).
_RESERVED = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)


def check_run_id(run_id: str) -> str:
    """Valide un identifiant de run (sûr comme nom de fichier).

    Args:
        run_id: identifiant à valider (1 à 128 caractères parmi lettres, chiffres, ``_``,
            ``-``, ``.`` ; pas de nom réservé par Windows).
    """
    if not _RUN_ID.match(run_id):
        raise CheckpointError(f"identifiant de run invalide : {run_id!r}")
    if run_id.split(".", 1)[0].upper() in _RESERVED:
        raise CheckpointError(
            f"identifiant de run invalide : {run_id!r} (nom réservé par Windows, "
            "refusé partout pour que les checkpoints restent portables)"
        )
    return run_id


_DURATION_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}


def parse_duration(value: str | float | timedelta) -> float:
    """Convertit une durée en secondes.

    Accepte un ``timedelta``, un nombre de secondes, ou ``"30d"``, ``"12h"``, ``"45m"``,
    ``"3600s"`` ; lève une ``ValueError`` claire sinon (durée négative comprise).

    Example:
        >>> parse_duration("30d"), parse_duration("12h"), parse_duration(90)
        (2592000.0, 43200.0, 90.0)
    """
    if isinstance(value, timedelta):
        seconds = value.total_seconds()
    elif isinstance(value, bool):
        raise ValueError(f"durée invalide {value!r}")
    elif isinstance(value, int | float):
        seconds = float(value)
    elif isinstance(value, str):
        text = value.strip().lower()
        unit = text[-1:] if text[-1:] in _DURATION_UNITS else "s"
        number = text[:-1] if text[-1:] in _DURATION_UNITS else text
        try:
            seconds = float(number) * _DURATION_UNITS[unit]
        except ValueError:
            raise ValueError(
                f"durée invalide {value!r} (exemples : 30d, 12h, 45m, 3600s)"
            ) from None
    else:
        raise ValueError(f"durée invalide {value!r}")
    if seconds < 0 or math.isnan(seconds):
        raise ValueError(f"durée invalide {value!r} : négative")
    return seconds


def _seconds(older_than: float | timedelta) -> float:
    seconds = older_than.total_seconds() if isinstance(older_than, timedelta) else older_than
    if seconds < 0:
        raise ValueError("older_than doit être positif ou nul")
    return float(seconds)


def _purgeable(state: dict[str, Any] | None, finished_only: bool) -> bool:
    return state is not None and (not finished_only or bool(state.get("finished")))


@runtime_checkable
class SupportsPurge(Protocol):
    """Stockage capable de supprimer les vieux checkpoints (rétention)."""

    def purge(self, older_than: float | timedelta = 0, *, finished_only: bool = True) -> list[str]:
        """Supprime les checkpoints plus vieux que ``older_than`` ; renvoie leurs run_id."""
        ...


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


@runtime_checkable
class SupportsClaims(Protocol):
    """Réservation exclusive d'un ``run_id`` (facultative pour un stockage maison)."""

    def claim(self, run_id: str) -> None:
        """Réserve le run ou lève :class:`~petri_decide.errors.RunLockedError` s'il est pris.

        Une réservation dont le détenteur a disparu (processus arrêté) doit être reprise.
        """
        ...

    def release(self, run_id: str) -> None:
        """Libère la réservation (sans erreur si elle n'est pas détenue)."""
        ...


def locked_message(run_id: str, holder: str = "") -> str:
    """Message d'erreur d'un run déjà en cours, avec la marche à suivre."""
    where = f" ({holder})" if holder else ""
    return (
        f"run {run_id!r} déjà en cours d'exécution{where} : rien n'a été exécuté. "
        "Attendez la fin de l'autre exécution ; si elle a été interrompue, reprenez le run "
        "avec resume() (ou `petri-decide resume`)"
    )


class MemoryCheckpointStore:
    """Checkpoints en mémoire (tests).

    Args:
        clock: horloge (secondes) qui date les sauvegardes, utilisée par la purge.
    """

    def __init__(self, *, clock: Callable[[], float] = time.time) -> None:
        self._states: dict[str, str] = {}
        self._saved_at: dict[str, float] = {}
        self._claims: set[str] = set()
        self._lock = threading.Lock()
        self._clock = clock

    def claim(self, run_id: str) -> None:
        """Réserve le run dans ce stockage (exclusif entre threads)."""
        with self._lock:
            if check_run_id(run_id) in self._claims:
                raise RunLockedError(locked_message(run_id, "dans ce processus"))
            self._claims.add(run_id)

    def release(self, run_id: str) -> None:
        """Libère la réservation."""
        with self._lock:
            self._claims.discard(run_id)

    def save(self, run_id: str, state: dict[str, Any]) -> None:
        """Copie profonde via JSON : l'état stocké ne bouge plus ensuite."""
        payload = json.dumps(state)
        with self._lock:
            self._states[check_run_id(run_id)] = payload
            self._saved_at[run_id] = self._clock()

    def load(self, run_id: str) -> dict[str, Any] | None:
        """Relit l'état."""
        with self._lock:
            payload = self._states.get(check_run_id(run_id))
        return None if payload is None else dict(json.loads(payload))

    def delete(self, run_id: str) -> None:
        """Supprime l'état."""
        with self._lock:
            self._states.pop(check_run_id(run_id), None)
            self._saved_at.pop(run_id, None)

    def purge(self, older_than: float | timedelta = 0, *, finished_only: bool = True) -> list[str]:
        """Supprime les runs (terminés, par défaut) sauvegardés il y a plus de ``older_than``.

        Les runs en cours d'exécution (réservés) ne sont jamais supprimés.
        """
        limit = self._clock() - _seconds(older_than)
        purged: list[str] = []
        with self._lock:
            for run_id in sorted(self._states):
                if run_id in self._claims or self._saved_at.get(run_id, 0.0) > limit:
                    continue
                if _purgeable(json.loads(self._states[run_id]), finished_only):
                    del self._states[run_id]
                    self._saved_at.pop(run_id, None)
                    purged.append(run_id)
        return purged

    def list_runs(self) -> list[str]:
        """Identifiants triés."""
        with self._lock:
            return sorted(self._states)


class FileCheckpointStore:
    """Un fichier JSON par run, écrit de façon atomique (fichier temporaire puis renommage).

    Args:
        directory: dossier des checkpoints (créé au besoin) ; de préférence sur un disque local.
    """

    def __init__(self, directory: str | Path) -> None:
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self._held: dict[str, IO[str]] = {}
        self._held_lock = threading.Lock()

    def _path(self, run_id: str) -> Path:
        return self.directory / f"{check_run_id(run_id)}.json"

    # -- réservation exclusive -------------------------------------------------------

    def _lock_path(self, run_id: str) -> Path:
        return self.directory / f"{check_run_id(run_id)}.lock"

    def claim(self, run_id: str) -> None:
        """Réserve le run par un verrou de fichier du système (``<run_id>.lock``).

        Exclusif entre threads et entre processus partageant le dossier. Le système
        libère le verrou si le processus meurt : un fichier ``.lock`` restant après un
        crash n'empêche donc pas la reprise.
        """
        path = self._lock_path(run_id)
        with self._held_lock:
            if run_id in self._held:
                raise RunLockedError(locked_message(run_id, "dans ce processus"))
            while True:
                stream = path.open("a+", encoding="utf-8")
                try:
                    _try_lock(stream)
                except BlockingIOError:
                    holder = _read_holder(path)
                    stream.close()
                    raise RunLockedError(locked_message(run_id, holder)) from None
                except BaseException:
                    stream.close()
                    raise
                # Le fichier a pu être supprimé (libération) entre l'ouverture et le verrou.
                try:
                    same = os.fstat(stream.fileno()).st_ino == path.stat().st_ino
                except FileNotFoundError:
                    same = False
                if same:
                    break
                stream.close()
            stream.seek(0)
            stream.truncate()
            stream.write(
                json.dumps(
                    {
                        "pid": os.getpid(),
                        "host": socket.gethostname(),
                        "since": time.strftime("%Y-%m-%d %H:%M:%S %z"),
                    }
                )
            )
            stream.flush()
            self._held[run_id] = stream

    def release(self, run_id: str) -> None:
        """Libère la réservation (supprime le fichier ``.lock`` puis rend le verrou)."""
        with self._held_lock:
            stream = self._held.pop(run_id, None)
            if stream is None:
                return
            if _WINDOWS:
                # Windows refuse de supprimer un fichier ouvert : on rend d'abord le
                # verrou ; si un autre processus a rouvert le fichier entre-temps, la
                # suppression échoue sans dommage (il le réutilise).
                stream.close()
                with contextlib.suppress(OSError):
                    self._lock_path(run_id).unlink()
                return
            with contextlib.suppress(OSError):
                self._lock_path(run_id).unlink()
            stream.close()  # rend le verrou du système

    def save(self, run_id: str, state: dict[str, Any]) -> None:
        """Écrit l'état sans jamais laisser un fichier à moitié écrit.

        Fichier temporaire synchronisé (``fsync``), renommage atomique (``os.replace``),
        puis ``fsync`` du dossier : après le retour, l'état survit à une coupure de courant.
        """
        target = self._path(run_id)
        handle, temporary = tempfile.mkstemp(dir=self.directory, prefix=".tmp-", suffix=".json")
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as stream:
                json.dump(state, stream, ensure_ascii=False)
                stream.flush()
                os.fsync(stream.fileno())
            _replace(temporary, target)
            fsync_directory(self.directory)  # le renommage lui-même survit à une coupure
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

    def purge(
        self,
        older_than: float | timedelta = 0,
        *,
        finished_only: bool = True,
        now: float | None = None,
    ) -> list[str]:
        """Supprime les checkpoints (de runs terminés, par défaut) plus vieux que ``older_than``.

        L'âge est celui de la dernière sauvegarde (date du fichier). Un run en cours
        d'exécution (verrou ``.lock`` tenu) n'est jamais supprimé ; un checkpoint illisible
        n'est supprimé qu'avec ``finished_only=False``. Renvoie les ``run_id`` supprimés.
        """
        limit = (time.time() if now is None else now) - _seconds(older_than)
        purged: list[str] = []
        for run_id in self.list_runs():
            path = self._path(run_id)
            try:
                if path.stat().st_mtime > limit:
                    continue
            except FileNotFoundError:
                continue
            try:
                self.claim(run_id)
            except RunLockedError:
                continue  # en cours d'exécution
            try:
                try:
                    state = self.load(run_id)
                except CheckpointError:
                    state = None if finished_only else {}
                if _purgeable(state, finished_only):
                    self.delete(run_id)
                    purged.append(run_id)
            finally:
                self.release(run_id)
        if purged:
            fsync_directory(self.directory)
        return purged


def _try_lock(stream: IO[str]) -> None:
    """Verrou exclusif non bloquant ; ``BlockingIOError`` s'il est déjà pris.

    POSIX : ``fcntl.flock`` sur tout le fichier. Windows : ``msvcrt.locking`` sur un
    octet situé à ``_LOCK_OFFSET`` (au-delà du contenu) ; le système rend le verrou à la
    fermeture du fichier ou à la mort du processus, comme ``flock``.
    """
    if _WINDOWS:
        msvcrt: Any = importlib.import_module("msvcrt")
        fd = stream.fileno()
        try:
            os.lseek(fd, _LOCK_OFFSET, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise BlockingIOError(str(exc)) from None
        finally:
            stream.seek(0)
    else:
        fcntl: Any = importlib.import_module("fcntl")
        fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _replace(source: str, target: Path) -> None:
    """Renomme atomiquement ``source`` en ``target`` (``os.replace``).

    Sous Windows, réessaie brièvement si la cible est ouverte ailleurs (lecteur
    concurrent, antivirus, indexation), ce qui y lève ``PermissionError``.
    """
    for attempt in range(_REPLACE_ATTEMPTS):
        try:
            Path(source).replace(target)
            return
        except PermissionError:
            if not _WINDOWS or attempt == _REPLACE_ATTEMPTS - 1:
                raise
            time.sleep(0.05 * 2**attempt)


def _read_holder(path: Path) -> str:
    """Détenteur d'un verrou, d'après le contenu du fichier (diagnostic seulement)."""
    try:
        info = json.loads(path.read_text(encoding="utf-8"))
        return f"processus {info['pid']} sur l'hôte {info['host']}, depuis {info['since']}"
    except (OSError, ValueError, KeyError, TypeError):
        return ""
