"""Destinations d'audit fournies : mémoire, fichier JSON Lines, base SQL (DB-API 2.0)."""

from __future__ import annotations

import json
import re
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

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
    """Ajoute un événement par ligne dans un fichier JSON Lines (thread-safe, flush immédiat)."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def emit(self, event: AuditEvent) -> None:
        """Écrit l'événement et force l'écriture sur disque."""
        line = json.dumps(event.to_dict(), ensure_ascii=False, sort_keys=True)
        with self._lock, self.path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
            handle.flush()


class DbApiAuditSink:
    """Écrit les événements dans une table SQL via n'importe quel pilote DB-API 2.0.

    ``connect`` est une fabrique de connexions (``lambda: sqlite3.connect("audit.db")``,
    ``lambda: psycopg.connect(dsn)``...). ``paramstyle`` : ``"qmark"`` (``?``, SQLite)
    ou ``"format"`` (``%s``, psycopg/PostgreSQL). La table est créée si besoin.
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
        self._conn: Any = None

    def _connection(self) -> Any:
        if self._conn is None:
            self._conn = self._connect()
            cursor = self._conn.cursor()
            cursor.execute(
                f"CREATE TABLE IF NOT EXISTS {self._table} ("
                "run_id VARCHAR(64) NOT NULL, seq INTEGER NOT NULL, ts DOUBLE PRECISION NOT NULL, "
                "kind VARCHAR(32) NOT NULL, payload TEXT NOT NULL, PRIMARY KEY (run_id, seq))"
            )
            self._conn.commit()
        return self._conn

    def emit(self, event: AuditEvent) -> None:
        """Insère l'événement et valide la transaction."""
        payload = json.dumps(event.to_dict(), ensure_ascii=False, sort_keys=True)
        with self._lock:
            conn = self._connection()
            cursor = conn.cursor()
            cursor.execute(self._insert, (event.run_id, event.seq, event.ts, event.kind, payload))
            conn.commit()

    def close(self) -> None:
        """Ferme la connexion si elle est ouverte."""
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None
