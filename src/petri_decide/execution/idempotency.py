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

**Effect lifecycle (ADR 0004).** Given an
:class:`~petri_decide.effects.EffectStore` instead of a receipt store, the wrapper
follows the effect state machine of :mod:`petri_decide.effects`: an unknown outcome is
settled by a :class:`~petri_decide.effects.Reconciler` or escalated to human review
(the run pauses with :class:`~petri_decide.errors.EffectReviewRequired`) instead of
taking ``on_failure``. Receipt stores keep the behavior above.

**Atomic begin.** Two callers that both read "no receipt" (outside the run's lease)
could both call. A store with ``begin_if_absent(key) -> bool`` (both built-in stores)
records the call only if no receipt exists, atomically: the second caller does not
call (it returns the stored output if the first finished, else raises
:class:`OutcomeUnknown`). A store without it keeps the former ``begin`` (safe under
the run's lease, ADR 0003).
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
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable

from .._fs import fsync_directory
from ..effects.lifecycle import Reconciler, run_effect
from ..effects.stores import EffectStore
from ..errors import CheckpointError, NotExecuted, OutcomeUnknown, ReceiptError
from ..persistence.codec import decode, encode, executor_models, model_registry
from ..persistence.formats import check_format, writer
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
    """Receipts in memory (tests, single process: lost with the process).

    The value is kept as JSON text, like the file store keeps it: a value that is not
    JSON is refused (``TypeError`` or ``ValueError``, the receipt stays as it was), and the
    caller can neither change a stored value nor the value read back.
    """

    def __init__(self) -> None:
        self._receipts: dict[str, tuple[str, str, float, float | None]] = {}
        self._lock = threading.Lock()

    def get(self, key: str) -> Receipt | None:
        """Receipt of ``key`` (a fresh copy of its value)."""
        with self._lock:
            found = self._receipts.get(key)
        if found is None:
            return None
        status, value, started, finished = found
        return Receipt(key, status, json.loads(value), started, finished)

    def begin(self, key: str) -> None:
        """Record the call in flight."""
        with self._lock:
            self._receipts[key] = (_IN_FLIGHT, "null", time.time(), None)

    def begin_if_absent(self, key: str) -> bool:
        """Record the call in flight only if ``key`` has no receipt; ``True`` if recorded."""
        with self._lock:
            if key in self._receipts:
                return False
            self._receipts[key] = (_IN_FLIGHT, "null", time.time(), None)
            return True

    def complete(self, key: str, value: Any) -> None:
        """Store the output (JSON text, checked before anything changes)."""
        payload = json.dumps(value, ensure_ascii=False)
        with self._lock:
            started = self._receipts[key][2] if key in self._receipts else time.time()
            self._receipts[key] = (_DONE, payload, started, time.time())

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
        unexpected = f"receipt of {key!r} unreadable: unexpected content"
        check_format(raw, "receipt", error=ReceiptError, unknown=unexpected)
        if raw.get("key") != key:
            raise ReceiptError(unexpected)
        return Receipt(key, raw["status"], raw.get("value"), raw["started"], raw.get("finished"))

    def begin(self, key: str) -> None:
        """Record the call in flight (atomic, synced)."""
        self._write(key, {"status": _IN_FLIGHT, "started": time.time(), "finished": None})

    def begin_if_absent(self, key: str) -> bool:
        """Record the call in flight only if ``key`` has no receipt (atomic, synced).

        The receipt is written to a temporary file, synced, then linked to its name with
        ``os.link``, which fails if the name exists: exactly one concurrent caller wins,
        across threads and processes, and nobody reads a partial receipt.
        """
        temporary = self._temporary(
            key, {"status": _IN_FLIGHT, "started": time.time(), "finished": None}
        )
        try:
            os.link(temporary, self._path(key))
        except FileExistsError:
            return False
        finally:
            Path(temporary).unlink(missing_ok=True)
        fsync_directory(self.directory)
        return True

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
        temporary = self._temporary(key, fields)
        try:
            Path(temporary).replace(self._path(key))
            fsync_directory(self.directory)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise

    def _temporary(self, key: str, fields: dict[str, Any]) -> str:
        """Synced temporary file holding the receipt of ``key`` (mode 0600)."""
        payload = {
            "format": RECEIPT_FORMAT,
            "format_version": 1,
            "writer": writer(),
            "key": key,
            **fields,
        }
        handle, temporary = tempfile.mkstemp(dir=self.directory, prefix=".tmp-", suffix=".json")
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as stream:  # mkstemp: mode 0600
                json.dump(payload, stream, ensure_ascii=False)
                stream.flush()
                os.fsync(stream.fileno())
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise
        return temporary


_FORWARDED = frozenset(
    {
        "sends_to_llm",
        "outgoing_text",
        "describe",
        "output_type",
        "timeout",
        "max_tokens",
        "model",
        "model_name",
        "model_settings",
    }
)
"""Attributes of the wrapped executor that :class:`Idempotent` exposes as its own."""


class Idempotent:
    """Executor wrapper that stores a receipt and never repeats an external effect.

    See the module for the guarantee and the remaining window.

    Args:
        executor: the executor with an external effect (a callable ``TaskView -> output``).
        store: receipt store, durable across processes in production
            (:class:`FileReceiptStore`, or your database through :class:`ReceiptStore`),
            or an effect store (:class:`~petri_decide.effects.FileEffectStore`) for the
            effect lifecycle with reconciliation and human review (ADR 0004).
        key: optional business key ``TaskView -> str`` (invoice, message identifier),
            appended to :attr:`TaskView.idempotency_key`.
        on_unknown: ``"fail"`` (default): a call in flight without receipt raises
            :class:`OutcomeUnknown` instead of calling again; ``"retry"``: call again
            with the same key, only if the external API deduplicates on it.
        reconciler: with an effect store, asks the remote side about an unknown outcome
            (:class:`~petri_decide.effects.Reconciler`); without one, an unknown outcome
            waits for a human.
        clock: wall clock of the effect records (tests inject one).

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
        store: ReceiptStore | EffectStore,
        *,
        key: Callable[[TaskView], str] | None = None,
        on_unknown: Literal["fail", "retry"] = "fail",
        reconciler: Reconciler | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if on_unknown not in ("fail", "retry"):
            raise ValueError("on_unknown must be 'fail' or 'retry'")
        self.lifecycle = isinstance(store, EffectStore)
        if reconciler is not None and not self.lifecycle:
            raise ValueError("reconciler needs an effect store (petri_decide.effects)")
        if reconciler is not None and not isinstance(reconciler, Reconciler):
            raise TypeError("reconciler must have a reconcile(record) method")
        self.executor = executor
        self.store: ReceiptStore | EffectStore = store
        self.key = key
        self.on_unknown = on_unknown
        self.reconciler = reconciler
        self.clock = clock
        self._models = model_registry(executor_models(executor))

    # The egress guard, the provenance and the production-strict profile (deadline,
    # response bound, model version) see the wrapped executor.
    def __getattr__(self, name: str) -> Any:
        if name in _FORWARDED:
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
        if isinstance(self.store, EffectStore):
            return run_effect(
                task,
                key,
                store=self.store,
                executor=self.executor,
                reconciler=self.reconciler,
                on_unknown=self.on_unknown,
                clock=self.clock,
                encode=self._encode,
                decode=self._decode,
            )
        store: ReceiptStore = self.store
        receipt = store.get(key)
        if receipt is not None and receipt.done:
            return self._decode(receipt.value)
        if receipt is not None and receipt.in_flight and self.on_unknown == "fail":
            started = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(receipt.started))
            raise OutcomeUnknown(
                f"call {key!r} started at {started} without a stored result: it may have "
                "happened; not called again. Reconcile with the provider using this key"
            )
        fenced = _fence(task)  # receipts are written under the run's lease (ADR 0003)
        begin_if_absent = _atomic_begin(store)
        if receipt is None and begin_if_absent is not None:
            with fenced():
                recorded = begin_if_absent(key)
            if not recorded:  # another caller recorded it between our read and now
                found = store.get(key)
                if found is not None and found.done:
                    return self._decode(found.value)
                raise OutcomeUnknown(
                    f"call {key!r} was started concurrently by another caller and has no "
                    "stored result yet: not called again. Reconcile with the provider "
                    "using this key"
                )
        else:
            with fenced():
                store.begin(key)
        try:
            output = self.executor(task)
        except NotExecuted:
            with fenced():
                store.release(key)  # the executor states that nothing happened
            raise
        # Any other exception propagates with the call left in flight (outcome unknown).
        try:
            value = self._encode(output)
        except CheckpointError as exc:
            raise OutcomeUnknown(
                f"call {key!r} done but its output cannot be stored as a receipt ({exc}); "
                "left in flight, never called again"
            ) from None
        with fenced():
            store.complete(key, value)
        return output

    def _encode(self, output: Any) -> Any:
        if isinstance(output, Outcome):
            return {_OUTCOME_TAG: output.name, "output": encode(output.output)}
        return encode(output)

    def _decode(self, value: Any) -> Any:
        if isinstance(value, dict) and _OUTCOME_TAG in value:
            return Outcome(value[_OUTCOME_TAG], decode(value.get("output"), models=self._models))
        return decode(value, models=self._models)


def _atomic_begin(store: Any) -> Callable[[str], bool] | None:
    """``store.begin_if_absent``, unless a subclass overrides ``begin`` but not it.

    A subclass that customizes ``begin`` (and inherits ``begin_if_absent``) keeps having
    its ``begin`` called, as before.
    """
    method = getattr(store, "begin_if_absent", None)
    if not callable(method):
        return None
    owners = {name: _owner(type(store), name) for name in ("begin", "begin_if_absent")}
    begin, atomic = owners["begin"], owners["begin_if_absent"]
    if begin is not None and atomic is not None and not issubclass(atomic, begin):
        return None
    return method  # type: ignore[no-any-return]


def _owner(cls: type, name: str) -> type | None:
    return next((klass for klass in cls.__mro__ if name in vars(klass)), None)


def _fence(task: Any) -> Callable[[], AbstractContextManager[None]]:
    """``task.fenced`` of a :class:`TaskView`; no fencing for another object."""
    fenced = getattr(task, "fenced", None)
    return fenced if callable(fenced) else nullcontext
