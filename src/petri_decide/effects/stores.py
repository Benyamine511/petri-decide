"""Effect stores: durable records of external effects (roadmap point 6, ADR 0004).

:class:`EffectStore` is three methods: :meth:`~EffectStore.get`, a compare-and-set
:meth:`~EffectStore.put` (the stored version must be the one just before the record's)
and :meth:`~EffectStore.records` (the review queue and the metrics read it). The state
machine is checked by :func:`~petri_decide.effects.records.advance` before any write,
so a store only has to make each write atomic, durable and conditional.

Why a new store next to :class:`~petri_decide.execution.idempotency.ReceiptStore`
rather than new methods on it: adding methods to that public protocol would break
the receipt stores of applications, and switching :class:`Idempotent` silently to
the new lifecycle would change what an unknown outcome does (it now pauses the run
for review instead of taking ``on_failure``). The effect store is opt-in;
:class:`FileEffectStore` uses the same file names as :class:`FileReceiptStore`, so it
reads the receipts written by 0.8.1 in place (``done`` as SUCCEEDED, ``in_flight`` as
IN_FLIGHT, hence UNKNOWN at the next attempt).
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import tempfile
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import IO, Protocol, runtime_checkable

from .._fs import fsync_directory, open_private, restrict
from ..errors import EffectConflictError, ReceiptError
from ..persistence.formats import check_format, writer
from ..persistence.store import _replace, _try_lock
from .records import EFFECT_FORMAT, EffectRecord, record_from_dict, record_from_receipt

__all__ = [
    "BEGUN_FORMAT",
    "EffectStore",
    "FileEffectStore",
    "MemoryEffectStore",
    "SupportsBegun",
]

BEGUN_FORMAT = "petri-decide/effect-begun@1"
"""Format of the per-run list of the effect keys a run has begun (ADR 0004)."""
_LOCK_FILE = ".effects.lock"
_BEGUN_SUFFIX = ".begun"
_LOCK_POLL = 0.001


@runtime_checkable
class EffectStore(Protocol):
    """Where effect records live. Every write must be atomic, durable and conditional."""

    def get(self, key: str) -> EffectRecord | None:
        """Record of ``key``, or ``None``."""
        ...

    def put(self, record: EffectRecord) -> None:
        """Write ``record`` if the stored version is ``record.version - 1`` (0: absent).

        Raises :class:`~petri_decide.errors.EffectConflictError` otherwise, writing
        nothing.
        """
        ...

    def records(self) -> Iterator[EffectRecord]:
        """Every record (any order)."""
        ...


@runtime_checkable
class SupportsBegun(Protocol):
    """Optional part of an effect store: the keys each run has begun.

    A record can disappear (its file deleted, a folder restored from an older copy).
    Without this list, a missing record reads as "never sent" and the effect would be
    sent again. A store that implements it notes the key **before** the IN_FLIGHT record
    is written and before the send, durably; the lifecycle then sends a missing record
    of a begun key to human review instead of sending it.
    """

    def remember_begun(self, run_id: str, key: str) -> None:
        """Note durably that ``run_id`` began the effect ``key`` (idempotent)."""
        ...

    def was_begun(self, run_id: str, key: str) -> bool:
        """True if ``run_id`` began ``key``; an unreadable list raises ``ReceiptError``."""
        ...


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _decode(payload: str) -> EffectRecord:
    raw = json.loads(payload)
    return record_from_dict(raw, raw["key"])


def _conflict(record: EffectRecord, found: EffectRecord | None) -> EffectConflictError:
    stored = 0 if found is None else found.version
    return EffectConflictError(
        f"effect {record.key!r} changed concurrently: version {stored} stored, "
        f"{record.version - 1} expected; nothing was written"
    )


class MemoryEffectStore:
    """Effect records in memory (tests, one process; lost with the process).

    Values are kept as JSON text, like the file store: a value that is not JSON is
    refused and the caller can change neither a stored value nor the value read back.
    """

    def __init__(self) -> None:
        self._records: dict[str, str] = {}
        self._begun: dict[str, set[str]] = {}
        self._lock = threading.Lock()

    def remember_begun(self, run_id: str, key: str) -> None:
        """Note that ``run_id`` began ``key`` (:class:`SupportsBegun`)."""
        with self._lock:
            self._begun.setdefault(run_id, set()).add(key)

    def was_begun(self, run_id: str, key: str) -> bool:
        """True if ``run_id`` began ``key`` (:class:`SupportsBegun`)."""
        with self._lock:
            return key in self._begun.get(run_id, set())

    def get(self, key: str) -> EffectRecord | None:
        """Record of ``key`` (a fresh copy)."""
        with self._lock:
            found = self._records.get(key)
        return None if found is None else record_from_dict(json.loads(found), key)

    def put(self, record: EffectRecord) -> None:
        """Compare-and-set write."""
        payload = json.dumps(record.to_dict(), ensure_ascii=False, allow_nan=False)
        with self._lock:
            found = self._records.get(record.key)
            stored = 0 if found is None else int(json.loads(found)["version"])
            if stored != record.version - 1:
                raise _conflict(record, None if found is None else _decode(found))
            self._records[record.key] = payload

    def records(self) -> Iterator[EffectRecord]:
        """Every record."""
        with self._lock:
            payloads = list(self._records.values())
        return iter([_decode(payload) for payload in payloads])


class FileEffectStore:
    """One JSON file per key, written atomically and synced, readable by the owner only.

    The folder is created ``0700`` and each record ``0600`` (POSIX): a record holds the
    result of the effect in clear, like a checkpoint. For each run, a file
    ``<sha256(run_id)[:40]>.begun`` lists the SHA-256 of the keys the run began
    (:class:`SupportsBegun`), written and synced before the effect's IN_FLIGHT record.
    Writes are serialized by an OS lock on ``.effects.lock`` in the folder
    (processes of one host; the folder must be
    on a local disk), which makes the compare-and-set atomic across processes.

    Args:
        directory: folder of the records (created if needed). A folder of
            :class:`~petri_decide.execution.idempotency.FileReceiptStore` receipts
            written by 0.8.1 is read as is.
        lock_timeout: seconds to wait for the folder lock, then ``ReceiptError``.
    """

    def __init__(self, directory: str | Path, *, lock_timeout: float = 10.0) -> None:
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        restrict(self.directory, 0o700)
        self.lock_timeout = lock_timeout
        self._thread_lock = threading.Lock()

    def _path(self, key: str) -> Path:
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:40]
        return self.directory / f"{digest}.json"

    def get(self, key: str) -> EffectRecord | None:
        """Record of ``key``; :class:`ReceiptError` (without content) if unreadable."""
        return self._read(self._path(key), key)

    # -- keys begun by each run (SupportsBegun) ------------------------------------

    def _begun_path(self, run_id: str) -> Path:
        return self.directory / f"{_digest(run_id)[:40]}{_BEGUN_SUFFIX}"

    def _begun_keys(self, run_id: str) -> list[str]:
        path = self._begun_path(run_id)
        unreadable = (
            f"effect store {self.directory.name!r}: the list of effects begun by run "
            f"{run_id!r} is unreadable"
        )
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        except (OSError, ValueError):
            raise ReceiptError(unreadable) from None
        if (
            not isinstance(raw, dict)
            or raw.get("format") != BEGUN_FORMAT
            or raw.get("run_id") != run_id
            or not isinstance(raw.get("keys"), list)
            or not all(isinstance(item, str) for item in raw["keys"])
        ):
            raise ReceiptError(unreadable)
        return list(raw["keys"])

    def remember_begun(self, run_id: str, key: str) -> None:
        """Add ``key`` to the list of ``run_id`` (synced file and folder; :class:`SupportsBegun`).

        The list holds the SHA-256 of each key, not the key itself.
        """
        with self._locked():
            keys = self._begun_keys(run_id)
            digest = _digest(key)
            if digest in keys:
                return
            payload = {
                "format": BEGUN_FORMAT,
                "format_version": 1,
                "writer": writer(),
                "run_id": run_id,
                "keys": [*keys, digest],
            }
            handle, temporary = tempfile.mkstemp(
                dir=self.directory, prefix=".tmp-", suffix=_BEGUN_SUFFIX
            )
            try:
                with os.fdopen(handle, "w", encoding="utf-8") as stream:  # mkstemp: 0600
                    json.dump(payload, stream, ensure_ascii=False)
                    stream.flush()
                    os.fsync(stream.fileno())
                _replace(temporary, self._begun_path(run_id))
                fsync_directory(self.directory)
            except BaseException:
                Path(temporary).unlink(missing_ok=True)
                raise

    def was_begun(self, run_id: str, key: str) -> bool:
        """True if ``run_id`` began ``key`` (:class:`SupportsBegun`)."""
        with self._locked():
            return _digest(key) in self._begun_keys(run_id)

    def _read(self, path: Path, key: str | None) -> EffectRecord | None:
        shown = "a record" if key is None else f"effect {key!r}"
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as exc:
            raise ReceiptError(f"{shown}: record unreadable ({type(exc).__name__})") from None
        unexpected = f"{shown}: record unreadable (unexpected content)"
        if not isinstance(raw, dict):
            raise ReceiptError(unexpected)
        name = key if key is not None else raw.get("key")
        if not isinstance(name, str):
            raise ReceiptError(unexpected)
        try:
            if str(raw.get("format", "")).startswith("petri-decide/receipt@"):
                check_format(raw, "receipt", error=ReceiptError, unknown=unexpected)
                return record_from_receipt(raw, name)
            check_format(raw, "effect", error=ReceiptError, unknown=unexpected)
            return record_from_dict(raw, name)
        except ReceiptError:
            raise
        except (KeyError, TypeError, ValueError):
            raise ReceiptError(unexpected) from None

    def put(self, record: EffectRecord) -> None:
        """Compare-and-set write (atomic rename, synced file and folder)."""
        payload = {
            "format": EFFECT_FORMAT,
            "format_version": 1,
            "writer": writer(),
            **record.to_dict(),
        }
        text = json.dumps(payload, ensure_ascii=False, allow_nan=False)
        path = self._path(record.key)
        with self._locked():
            found = self._read(path, record.key)
            if (0 if found is None else found.version) != record.version - 1:
                raise _conflict(record, found)
            handle, temporary = tempfile.mkstemp(dir=self.directory, prefix=".tmp-", suffix=".json")
            try:
                with os.fdopen(handle, "w", encoding="utf-8") as stream:  # mkstemp: 0600
                    stream.write(text)
                    stream.flush()
                    os.fsync(stream.fileno())
                _replace(temporary, path)
                fsync_directory(self.directory)
            except BaseException:
                Path(temporary).unlink(missing_ok=True)
                raise

    def records(self) -> Iterator[EffectRecord]:
        """Every record of the folder (receipts of 0.8.1 included)."""
        for path in sorted(self.directory.glob("*.json")):
            found = self._read(path, None)
            if found is not None:
                yield found

    @contextlib.contextmanager
    def _locked(self) -> Iterator[None]:
        with self._thread_lock:
            stream: IO[str] = open_private(self.directory / _LOCK_FILE, 0o600, "a+")
            try:
                deadline = time.monotonic() + self.lock_timeout
                while True:
                    try:
                        _try_lock(stream)
                        break
                    except BlockingIOError:
                        if time.monotonic() >= deadline:
                            raise ReceiptError(
                                f"effect store {self.directory.name!r}: its lock stayed "
                                f"taken for {self.lock_timeout:g} s; nothing was written"
                            ) from None
                        time.sleep(_LOCK_POLL)
                yield
            finally:
                stream.close()  # gives the OS lock back
