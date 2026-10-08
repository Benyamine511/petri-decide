"""Destinations d'audit fournies : mémoire, fichier JSON Lines, base SQL (DB-API 2.0)."""

from __future__ import annotations

import contextlib
import json
import os
import queue
import re
import threading
from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .._fs import fsync_directory
from .events import AuditEvent

_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class MemoryAuditSink:
    """Garde les événements en mémoire (tests, inspection interactive)."""

    def __init__(self) -> None:
        self.events: list[AuditEvent] = []
        self._lock = threading.Lock()

    def emit(self, event: AuditEvent) -> None:
        """Ajoute l'événement à :attr:`events`."""
        with self._lock:
            self.events.append(event)


class JsonlAuditSink:
    """Ajoute un événement par ligne dans un fichier JSON Lines (thread-safe).

    Avec ``fsync=True`` (défaut), ``emit`` ne rend la main qu'une fois la ligne écrite
    **sur le disque** (``flush`` puis ``os.fsync`` ; le dossier est aussi synchronisé à la
    création du fichier) : un événement émis survit à un arrêt brutal du processus comme
    à une coupure de courant. ``fsync=False`` se contente de ``flush`` (la ligne est
    transmise au système, qui l'écrira plus tard) : plus rapide, survit à un arrêt du
    processus mais **pas** à une coupure de courant ou à un plantage du système.

    Args:
        path: fichier JSON Lines (créé au besoin, complété sinon).
        fsync: attend l'écriture sur disque à chaque ``emit`` (défaut ``True``).
    """

    def __init__(self, path: str | Path, *, fsync: bool = True) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.fsync = fsync
        self._lock = threading.Lock()

    def emit(self, event: AuditEvent) -> None:
        """Écrit l'événement (sur disque si ``fsync``, voir la classe)."""
        line = json.dumps(event.to_dict(), ensure_ascii=False, sort_keys=True)
        with self._lock:
            created = not self.path.exists()
            with self.path.open("a", encoding="utf-8", newline="\n") as handle:
                handle.write(line + "\n")
                handle.flush()
                if self.fsync:
                    os.fsync(handle.fileno())
            if self.fsync and created:
                fsync_directory(self.path.parent)


class DbApiAuditSink:
    """Écrit les événements dans une table SQL via n'importe quel pilote DB-API 2.0.

    ``connect`` est une fabrique de connexions (``lambda: sqlite3.connect("audit.db")``,
    ``lambda: psycopg.connect(dsn)``...). ``paramstyle`` : ``"qmark"`` (``?``, SQLite)
    ou ``"format"`` (``%s``, psycopg/PostgreSQL). La table est créée si besoin.

    Utilisable depuis plusieurs threads (``run_many``, fan-out parallèle) : toutes les
    écritures passent par **un thread d'écriture dédié**, propriétaire de l'unique
    connexion. Une connexion SQLite créée sans ``check_same_thread=False`` fonctionne
    donc aussi. ``emit`` reste synchrone : il rend la main une fois la transaction
    validée et relève l'erreur du pilote dans le thread appelant (audit *fail-closed*).
    """

    def __init__(
        self,
        connect: Callable[[], Any],
        *,
        table: str = "petri_decide_audit",
        paramstyle: str = "qmark",
    ) -> None:
        if not _IDENTIFIER.match(table):
            raise ValueError("nom de table invalide")
        if paramstyle not in ("qmark", "format"):
            raise ValueError("paramstyle doit être 'qmark' ou 'format'")
        self._connect = connect
        self._table = table
        marker = "?" if paramstyle == "qmark" else "%s"
        self._insert = (
            f"INSERT INTO {table} (run_id, seq, ts, kind, payload) "
            f"VALUES ({marker}, {marker}, {marker}, {marker}, {marker})"
        )
        self._lock = threading.Lock()
        self._queue: queue.SimpleQueue[_Job | None] | None = None
        self._writer: threading.Thread | None = None

    # -- thread d'écriture ------------------------------------------------------

    def _submit(self, job: _Job) -> None:
        with self._lock:
            if self._writer is None or not self._writer.is_alive():
                self._queue = queue.SimpleQueue()
                self._writer = threading.Thread(
                    target=self._write_loop,
                    args=(self._queue,),
                    name=f"petri-decide-audit-{self._table}",
                    daemon=True,
                )
                self._writer.start()
            assert self._queue is not None
            self._queue.put(job)

    def _open(self) -> Any:
        conn = self._connect()
        cursor = conn.cursor()
        cursor.execute(
            f"CREATE TABLE IF NOT EXISTS {self._table} ("
            "run_id VARCHAR(64) NOT NULL, seq INTEGER NOT NULL, ts DOUBLE PRECISION NOT NULL, "
            "kind VARCHAR(32) NOT NULL, payload TEXT NOT NULL, PRIMARY KEY (run_id, seq))"
        )
        conn.commit()
        return conn

    def _write_loop(self, jobs: queue.SimpleQueue[_Job | None]) -> None:
        conn: Any = None
        while True:
            job = jobs.get()
            if job is None:  # fermeture demandée
                if conn is not None:
                    conn.close()
                return
            try:
                if conn is None:
                    conn = self._open()
                cursor = conn.cursor()
                cursor.execute(self._insert, job.params)
                conn.commit()
            except BaseException as exc:  # noqa: BLE001 (relevée dans le thread de l'emit)
                if conn is not None and not _rollback(conn):
                    conn = None  # connexion inutilisable : on en rouvrira une au prochain emit
                job.result.set_exception(exc)
            else:
                job.result.set_result(None)

    # -- API -----------------------------------------------------------------------

    def emit(self, event: AuditEvent) -> None:
        """Insère l'événement et valide la transaction (bloquant, depuis n'importe quel thread)."""
        payload = json.dumps(event.to_dict(), ensure_ascii=False, sort_keys=True)
        job = _Job((event.run_id, event.seq, event.ts, event.kind, payload), Future())
        self._submit(job)
        job.result.result()

    def close(self) -> None:
        """Ferme la connexion (dans le thread d'écriture) ; un ``emit`` ultérieur la rouvre."""
        with self._lock:
            writer, jobs = self._writer, self._queue
            self._writer = self._queue = None
        if writer is not None and jobs is not None and writer.is_alive():
            jobs.put(None)
            writer.join()


@dataclass(frozen=True)
class _Job:
    params: tuple[Any, ...]
    result: Future[None]


def _rollback(conn: Any) -> bool:
    """Annule la transaction en cours ; ``False`` si la connexion est inutilisable."""
    try:
        conn.rollback()
    except Exception:  # noqa: BLE001 (rollback impossible : connexion à rouvrir)
        with contextlib.suppress(Exception):
            conn.close()
        return False
    return True
