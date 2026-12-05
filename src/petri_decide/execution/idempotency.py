"""Idempotent external effects: receipts of executions (0.7.0).

A resumption replays the step that was in progress (*at least once*): an executor with an
external effect (payment, e-mail, message, write to another system) could run twice.
:class:`Idempotent` wraps such an executor:

1. it reads the receipt of the execution's key; a completed receipt is returned as the
   output, without calling the executor;
2. otherwise it records the call **in flight** (atomic write), calls the executor, then
   stores the output as a completed receipt (atomic write) before returning it.

The key is :attr:`TaskView.idempotency_key` (``run_id:transition:n``), plus an optional
business key: stable across retries after a failure and resumptions, never an attempt
number. Give the same key to the external API (``Idempotency-Key`` header, message
identifier...): it is what closes the remaining window.

**Remaining window, stated precisely.** Between the call and the completed receipt, a
crash (or an exception that does not say whether the effect happened) leaves the call in
flight. On the next attempt the wrapper cannot know whether the external effect
happened, so by default it does **not** call again: it raises :class:`OutcomeUnknown`
(the net takes ``on_failure``; reconcile with the provider using the key). With
``on_unknown="retry"`` it calls again with the **same** key, which is only safe if the
external API deduplicates on that key. A crash before the call starts (nothing in
flight) is simply called again. No setting gives exactly-once execution end to end: it
needs the external system's cooperation (idempotency key, or a transactional outbox, see
``docs/idempotency.md``).

An executor that knows its effect did not happen (validation refused before any debit)
raises :class:`NotExecuted`: the call is released and the next attempt calls again.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable

from .._fs import fsync_directory
from ..errors import CheckpointError, NotExecuted, OutcomeUnknown, ReceiptError
from ..persistence.codec import decode, encode, executor_models, model_registry
from .task import Outcome, TaskView

__all__ = [
    "FileReceiptStore",
    "Idempotent",
    "MemoryReceiptStore",
    "Receipt",
    "ReceiptStore",
]

RECEIPT_FORMAT = "petri-decide/receipt@1"
_IN_FLIGHT = "in_flight"
_DONE = "done"
_OUTCOME_TAG = "__petri_outcome__"


@dataclass(frozen=True)
class Receipt:
    """State of an execution's key in a receipt store."""

    key: str
    status: str
    """``"in_flight"`` (call started, no result stored) or ``"done"``."""
    value: Any = None
    """Stored output (encoded with the checkpoint codec) when ``done``."""
    started: float = 0.0
    finished: float | None = None

    @property
    def done(self) -> bool:
        """The output is stored: return it instead of calling again."""
        return self.status == _DONE

    @property
    def in_flight(self) -> bool:
        """A call started and has no stored output: its outcome is unknown."""
        return self.status == _IN_FLIGHT


@runtime_checkable
class ReceiptStore(Protocol):
    """Where receipts live. Every write must be atomic and durable before returning."""

    def get(self, key: str) -> Receipt | None:
        """Receipt of ``key``, or ``None`` (never called, or released)."""
        ...

    def begin(self, key: str) -> None:
        """Record that a call for ``key`` is about to start (``in_flight``)."""
        ...

    def complete(self, key: str, value: Any) -> None:
        """Store the output of the call (``done``); ``value`` is JSON (already encoded)."""
        ...

    def release(self, key: str) -> None:
        """Forget ``key``: the call certainly did not happen."""
        ...


class MemoryReceiptStore:
    """Receipts in memory (tests, single process: lost with the process)."""

    def __init__(self) -> None:
        self._receipts: dict[str, Receipt] = {}
        self._lock = threading.Lock()

    def get(self, key: str) -> Receipt | None:
        """Receipt of ``key``."""
        with self._lock:
            return self._receipts.get(key)

    def begin(self, key: str) -> None:
        """Record the call in flight."""
        with self._lock:
            self._receipts[key] = Receipt(key, _IN_FLIGHT, started=time.time())

    def complete(self, key: str, value: Any) -> None:
        """Store the output."""
        with self._lock:
            started = self._receipts[key].started if key in self._receipts else time.time()
            self._receipts[key] = Receipt(key, _DONE, value, started, time.time())

    def release(self, key: str) -> None:
        """Forget ``key``."""
        with self._lock:
            self._receipts.pop(key, None)


class FileReceiptStore:
    """One JSON file per key, written atomically and synced, readable by the owner only.

    The folder is created ``0700`` and each receipt ``0600`` (POSIX): a receipt holds the
    output of the execution in clear, like a checkpoint. Keep it with the checkpoints.

    Args:
        directory: folder of the receipts (created if needed).
    """

    def __init__(self, directory: str | Path) -> None:
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)

    def _path(self, key: str) -> Path:
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:40]
        return self.directory / f"{digest}.json"

    def get(self, key: str) -> Receipt | None:
        """Receipt of ``key``; raises :class:`ReceiptError` if its file is unreadable."""
        path = self._path(key)
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as exc:
            raise ReceiptError(f"receipt of {key!r} unreadable: {type(exc).__name__}") from None
        if (
            not isinstance(raw, dict)
            or raw.get("format") != RECEIPT_FORMAT
            or raw.get("key") != key
        ):
            raise ReceiptError(f"receipt of {key!r} unreadable: unexpected content")
        return Receipt(key, raw["status"], raw.get("value"), raw["started"], raw.get("finished"))

    def begin(self, key: str) -> None:
        """Record the call in flight (atomic, synced)."""
        self._write(key, {"status": _IN_FLIGHT, "started": time.time(), "finished": None})

    def complete(self, key: str, value: Any) -> None:
        """Store the output (atomic, synced)."""
        previous = self.get(key)
        started = previous.started if previous is not None else time.time()
        self._write(
            key, {"status": _DONE, "value": value, "started": started, "finished": time.time()}
        )

    def release(self, key: str) -> None:
        """Delete the receipt of ``key``."""
        with contextlib.suppress(FileNotFoundError):
            self._path(key).unlink()
        fsync_directory(self.directory)

    def _write(self, key: str, fields: dict[str, Any]) -> None:
        payload = {"format": RECEIPT_FORMAT, "key": key, **fields}
        handle, temporary = tempfile.mkstemp(dir=self.directory, prefix=".tmp-", suffix=".json")
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as stream:  # mkstemp: mode 0600
                json.dump(payload, stream, ensure_ascii=False)
                stream.flush()
                os.fsync(stream.fileno())
            Path(temporary).replace(self._path(key))
            fsync_directory(self.directory)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise


class Idempotent:
    """Executor wrapper that stores a receipt and never repeats an external effect.

    See the module for the guarantee and the remaining window.

    Args:
        executor: the executor with an external effect (a callable ``TaskView -> output``).
        store: receipt store, durable across processes in production
            (:class:`FileReceiptStore`, or your database through :class:`ReceiptStore`).
        key: optional business key ``TaskView -> str`` (invoice, message identifier),
            appended to :attr:`TaskView.idempotency_key`.
        on_unknown: ``"fail"`` (default): a call in flight without receipt raises
            :class:`OutcomeUnknown` instead of calling again; ``"retry"``: call again
            with the same key, only if the external API deduplicates on it.

    Example:
        >>> from petri_decide import Idempotent, MemoryReceiptStore
        >>> calls = []
        >>> pay = Idempotent(lambda task: calls.append(1) or {"paid": 10}, MemoryReceiptStore())
        >>> pay.on_unknown
        'fail'
    """

    def __init__(
        self,
        executor: Callable[[TaskView], Any],
        store: ReceiptStore,
        *,
        key: Callable[[TaskView], str] | None = None,
        on_unknown: Literal["fail", "retry"] = "fail",
    ) -> None:
        if on_unknown not in ("fail", "retry"):
            raise ValueError("on_unknown must be 'fail' or 'retry'")
        self.executor = executor
        self.store = store
        self.key = key
        self.on_unknown = on_unknown
        self._models = model_registry(executor_models(executor))

    # The egress guard and the provenance see the wrapped executor.
    def __getattr__(self, name: str) -> Any:
        if name in ("sends_to_llm", "outgoing_text", "describe", "output_type"):
            return getattr(self.executor, name)
        raise AttributeError(name)

    def receipt_key(self, task: TaskView) -> str:
        """Key of this execution: :attr:`TaskView.idempotency_key` [``:`` business key]."""
        if self.key is None:
            return task.idempotency_key
        return f"{task.idempotency_key}:{self.key(task)}"

    def __call__(self, task: TaskView) -> Any:
        """Return the stored output, or call once and store it (see the module)."""
        key = self.receipt_key(task)
        receipt = self.store.get(key)
        if receipt is not None and receipt.done:
            return self._decode(receipt.value)
        if receipt is not None and receipt.in_flight and self.on_unknown == "fail":
            started = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(receipt.started))
            raise OutcomeUnknown(
                f"call {key!r} started at {started} without a stored result: it may have "
                "happened; not called again. Reconcile with the provider using this key"
            )
        self.store.begin(key)
        try:
            output = self.executor(task)
        except NotExecuted:
            self.store.release(key)  # the executor states that nothing happened
            raise
        # Any other exception propagates with the call left in flight (outcome unknown).
        try:
            value = self._encode(output)
        except CheckpointError as exc:
            raise OutcomeUnknown(
                f"call {key!r} done but its output cannot be stored as a receipt ({exc}); "
                "left in flight, never called again"
            ) from None
        self.store.complete(key, value)
        return output

    def _encode(self, output: Any) -> Any:
        if isinstance(output, Outcome):
            return {_OUTCOME_TAG: output.name, "output": encode(output.output)}
        return encode(output)

    def _decode(self, value: Any) -> Any:
        if isinstance(value, dict) and _OUTCOME_TAG in value:
            return Outcome(value[_OUTCOME_TAG], decode(value.get("output"), models=self._models))
        return decode(value, models=self._models)
