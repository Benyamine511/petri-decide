"""Choice of the single-host run coordinator: files with OS locks or SQLite (WAL), measured.

Run:  python benchmarks/coordinator_backends.py [--ops 2000] [--dir PATH] [--json]

Compares the shipped :class:`~petri_decide.FileRunCoordinator` with a minimal SQLite
prototype written here for the comparison only (not shipped): same rules (lease, token,
generation), WAL journal, ``synchronous=FULL``, one ``BEGIN IMMEDIATE`` transaction per
operation. A fenced write must keep the run locked while the checkpoint is written, so
the SQLite transaction stays open during the write. Measures, per operation, acquire +
release, renew, a fenced write around an empty body and around a real checkpoint save
(``FileCheckpointStore``, fsync), then 8 threads writing checkpoints of 8 different runs
in parallel. Synthetic data; the numbers measure the disk of the machine that runs it.
"""

from __future__ import annotations

import argparse
import json
import secrets
import sqlite3
import statistics
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from petri_decide import (
    FencedOffError,
    FileCheckpointStore,
    FileRunCoordinator,
    Lease,
    MemoryAuditSink,
    Orchestrator,
    example_config,
)

STATE = {"run_id": "bench", "marking": {"start": 1}, "data": {"note": "synthetic"}}


class SqliteCoordinatorPrototype:
    """Minimal SQLite coordinator, for this comparison only."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._local = threading.local()
        self._connections: list[sqlite3.Connection] = []
        self._lock = threading.Lock()
        con = self._con()
        con.execute(
            "CREATE TABLE IF NOT EXISTS runs (run_id TEXT PRIMARY KEY, token INTEGER, "
            "owner TEXT, expires_at REAL, released INTEGER, generation INTEGER)"
        )

    def _con(self) -> sqlite3.Connection:
        con = getattr(self._local, "con", None)
        if con is None:
            con = sqlite3.connect(self.path, isolation_level=None, check_same_thread=False)
            con.execute("PRAGMA journal_mode=WAL")
            con.execute("PRAGMA synchronous=FULL")
            con.execute("PRAGMA busy_timeout=10000")
            self._local.con = con
            with self._lock:
                self._connections.append(con)
        return con

    def close(self) -> None:
        """Close the connections."""
        for con in self._connections:
            con.close()

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        con = self._con()
        con.execute("BEGIN IMMEDIATE")
        try:
            yield con
        except BaseException:
            con.execute("ROLLBACK")
            raise
        con.execute("COMMIT")

    def acquire(self, run_id: str, ttl: float) -> Lease:
        """Same rules as the shipped coordinators."""
        now = time.time()
        with self._tx() as con:
            row = con.execute(
                "SELECT token, released, expires_at FROM runs WHERE run_id = ?", (run_id,)
            ).fetchone()
            token = 0 if row is None else row[0]
            if row is not None and not row[1] and now < row[2]:
                raise RuntimeError("locked")
            owner = secrets.token_hex(8)
            con.execute(
                "INSERT INTO runs VALUES (?, ?, ?, ?, 0, NULL) ON CONFLICT(run_id) DO UPDATE "
                "SET token = excluded.token, owner = excluded.owner, "
                "expires_at = excluded.expires_at, released = 0",
                (run_id, token + 1, owner, now + ttl),
            )
        return Lease(run_id, token + 1, owner, now + ttl, ttl)

    def _verify(self, con: sqlite3.Connection, lease: Lease) -> None:
        row = con.execute(
            "SELECT token, owner, released, expires_at FROM runs WHERE run_id = ?",
            (lease.run_id,),
        ).fetchone()
        if row is None or (row[0], row[1]) != (lease.token, lease.owner) or row[2]:
            raise FencedOffError("not the current lease")
        if time.time() >= row[3]:
            raise FencedOffError("expired")

    def renew(self, lease: Lease) -> Lease:
        """Extend the lease."""
        with self._tx() as con:
            self._verify(con, lease)
            expires = time.time() + lease.ttl
            con.execute("UPDATE runs SET expires_at = ? WHERE run_id = ?", (expires, lease.run_id))
        return Lease(lease.run_id, lease.token, lease.owner, expires, lease.ttl)

    def release(self, lease: Lease) -> None:
        """Give the lease back."""
        with self._tx() as con:
            self._verify(con, lease)
            con.execute("UPDATE runs SET released = 1 WHERE run_id = ?", (lease.run_id,))

    @contextmanager
    def fenced(self, lease: Lease, *, generation: int | None = None) -> Iterator[None]:
        """Transaction kept open during the write."""
        with self._tx() as con:
            self._verify(con, lease)
            yield
            if generation is not None:
                con.execute(
                    "UPDATE runs SET generation = ? WHERE run_id = ?", (generation, lease.run_id)
                )


def _per_op(count: int, action: Callable[[int], Any]) -> float:
    samples = []
    for i in range(count):
        t0 = time.perf_counter()
        action(i)
        samples.append((time.perf_counter() - t0) * 1e6)
    return round(statistics.median(samples), 1)


def _measure(name: str, coordinator: Any, folder: Path, ops: int) -> dict[str, Any]:
    store = FileCheckpointStore(folder / "checkpoints")
    row: dict[str, Any] = {"backend": name}

    def cycle(i: int) -> None:
        coordinator.release(coordinator.acquire(f"cycle-{i}", 30.0))

    row["acquire_release_us_p50"] = _per_op(ops, cycle)
    lease = coordinator.acquire("held", 30.0)
    row["renew_us_p50"] = _per_op(ops, lambda _: coordinator.renew(lease))

    def empty(i: int) -> None:
        with coordinator.fenced(lease, generation=i + 2):
            pass

    row["fenced_empty_us_p50"] = _per_op(ops, empty)
    writes = max(50, ops // 10)
    row["checkpoint_save_us_p50"] = _per_op(writes, lambda _: store.save("plain", STATE))

    def fenced_save(i: int) -> None:
        with coordinator.fenced(lease, generation=ops + i + 2):
            store.save("held", STATE)

    row["fenced_checkpoint_save_us_p50"] = _per_op(writes, fenced_save)
    row["parallel_8_runs_checkpoints_per_s"] = _parallel(coordinator, store, writes)
    return row


def _parallel(coordinator: Any, store: FileCheckpointStore, writes: int) -> float:
    leases = [coordinator.acquire(f"parallel-{t}", 30.0) for t in range(8)]
    barrier = threading.Barrier(8)

    def worker(t: int) -> None:
        barrier.wait()
        for i in range(writes):
            with coordinator.fenced(leases[t], generation=i + 1):
                store.save(f"parallel-{t}", STATE)

    threads = [threading.Thread(target=worker, args=(t,)) for t in range(8)]
    started = time.perf_counter()
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return round(8 * writes / (time.perf_counter() - started), 1)


def _runs(coordinator: Any, folder: Path, runs: int, concurrency: int) -> float:
    """Runs per second of the reference workflow (file checkpoints, memory audit)."""
    with Orchestrator(
        example_config(),
        checkpoints=FileCheckpointStore(folder / f"runs-{concurrency}"),
        coordinator=coordinator,
        audit=MemoryAuditSink(),
        audit_key=secrets.token_urlsafe(32),  # synthetic, in memory only
    ) as orch:
        started = time.perf_counter()
        orch.run_many(["Résume ce paragraphe."] * runs, concurrency=concurrency)
        return round(runs / (time.perf_counter() - started), 1)


def main() -> None:
    """Measure both backends and print one line (or JSON) per backend."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ops", type=int, default=2000)
    parser.add_argument("--dir", default=None, help="directory on the disk to measure")
    parser.add_argument("--runs", type=int, default=300)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="petri-coord-", dir=args.dir) as base:
        root = Path(base)
        (root / "file").mkdir()
        (root / "sqlite").mkdir()
        for name in ("none", "file-runs", "sqlite-runs"):
            (root / name).mkdir()
        rows: list[dict[str, Any]] = []
        prototype_runs = SqliteCoordinatorPrototype(root / "sqlite-runs" / "leases.db")
        try:
            for concurrency in (1, 8):
                rows.append(
                    {
                        "orchestrated_runs": args.runs,
                        "concurrency": concurrency,
                        "no_coordinator_run_s": _runs(None, root / "none", args.runs, concurrency),
                        "files_run_s": _runs(
                            FileRunCoordinator(root / "file-runs" / "leases"),
                            root / "file-runs",
                            args.runs,
                            concurrency,
                        ),
                        "sqlite_prototype_run_s": _runs(
                            prototype_runs, root / "sqlite-runs", args.runs, concurrency
                        ),
                    }
                )
        finally:
            prototype_runs.close()
        rows += [
            _measure(
                "files + OS locks",
                FileRunCoordinator(root / "file" / "leases"),
                root / "file",
                args.ops,
            )
        ]
        prototype = SqliteCoordinatorPrototype(root / "sqlite" / "leases.db")
        try:
            rows.append(_measure("sqlite WAL (prototype)", prototype, root / "sqlite", args.ops))
        finally:
            prototype.close()
    if args.json:
        print(json.dumps(rows, indent=2))
    else:
        for row in rows:
            print(row)


if __name__ == "__main__":
    main()
