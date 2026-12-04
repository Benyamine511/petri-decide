"""Checkpoints of the runs: save, integrity, restore, claims and retention (internal)."""

from __future__ import annotations

import hmac
import logging
import threading
import time
import warnings
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Any

from .._version import __version__
from ..audit.chain import DEFAULT_AUDIT_KEY_ENV, AuditHasher
from ..config.loader import WorkflowConfig
from ..errors import CheckpointError, CheckpointIntegrityWarning, RunLockedError
from ..execution.task import Task
from ..persistence.codec import decode, encode
from ..persistence.store import CheckpointStore, SupportsClaims, SupportsPurge, locked_message
from ..routing.gate import Decision
from .state import RunState

__all__ = ["CHECKPOINT_FORMAT", "CHECKPOINT_FORMAT_V1", "CheckpointManager", "legacy_force"]

CHECKPOINT_FORMAT = "petri-decide/checkpoint@2"
# 0.5.0 format, without signature: resumable only without audit key, with
# accept_unsigned=True (second round of 0.5.1, SecOps N3).
CHECKPOINT_FORMAT_V1 = "petri-decide/checkpoint@1"

# Runs in progress in this process, per checkpoint store (None: without store).
_ACTIVE_RUNS: set[tuple[int | None, str]] = set()
_ACTIVE_RUNS_LOCK = threading.Lock()
_LOG = logging.getLogger("petri_decide.orchestrator")


class CheckpointManager:
    """Checkpoints of an orchestrator (``store=None``: nothing is saved).

    Args:
        store: checkpoint store, or ``None``.
        hasher: audit hasher (checkpoint ``mac`` and text fingerprint).
        config: configuration of the orchestrator (fingerprint, net).
        models: classes restorable from a checkpoint (see :mod:`.persistence.codec`).
        seq_block: size of the block of audit numbers reserved by each checkpoint.
        keep_finished_data: keep the text, data and outputs of a finished run.
        retention: age in seconds of the finished checkpoints to purge (``None``: none).
    """

    def __init__(
        self,
        store: CheckpointStore | None,
        hasher: AuditHasher,
        config: WorkflowConfig,
        *,
        models: dict[str, type],
        seq_block: int,
        keep_finished_data: bool = False,
        retention: float | None = None,
    ) -> None:
        self.store = store
        self._hasher = hasher
        self._config = config
        self._models = models
        self._seq_block = seq_block
        self._keep_finished_data = keep_finished_data
        self._retention = retention
        self._last_purge = float("-inf")
        self._purge_lock = threading.Lock()
        self._purge_thread: threading.Thread | None = None

    # -- save and restore -------------------------------------------------------

    def exists(self, run_id: str) -> bool:
        """True if a checkpoint is saved for ``run_id``."""
        return self.store is not None and self.store.load(run_id) is not None

    def save(self, state: RunState) -> None:
        """Write the run's checkpoint (nothing without store) and reserve a block of ``seq``."""
        if self.store is None:
            return
        # Each checkpoint reserves a block of seq covering at least a complete step.
        state.seq_reserved = max(state.seq_reserved, state.seq + self._seq_block)
        task = state.task
        redact = state.finished and not self._keep_finished_data
        if redact:  # raw data not kept once the run is finished
            task = Task(run_id=task.run_id, text="")
        checkpoint: dict[str, Any] = {
            "format": CHECKPOINT_FORMAT,
            "petri_decide": __version__,
            "config_hash": self._config.fingerprint,
            "run_id": state.run_id,
            "marking": dict(state.marking),
            "text": task.text,
            "data": encode(task.data, models=self._models),
            "output": encode(task.output, models=self._models),
            "outputs": encode(task.outputs, models=self._models),
            "errors": list(task.errors),
            "path": list(state.path),
            "decisions": [d.to_dict() for d in state.decisions],
            "fires": state.fires,
            "calls": state.calls,
            "seq": state.seq,
            "seq_reserved": max(state.seq_reserved, state.seq),
            "last_hash": state.last_hash,
            "audit_chain": self._hasher.algorithm,
            "audit_key_id": self._hasher.key_id,
            "input_hash": state.input_hash,
            "finished": state.finished,
            "final_state": state.final_state,
            "last_failure": state.last_failure,
            "text_hash": self._hasher.text(task.text),
            **({"redacted": True} if redact else {}),
        }
        checkpoint["mac"] = self._hasher.checkpoint_mac(checkpoint)
        self.store.save(state.run_id, checkpoint)

    def load(
        self, run_id: str, *, force_config: bool = False, accept_unsigned: bool = False
    ) -> RunState:
        """State of a saved run, after the format, audit key, integrity and config checks.

        Args:
            run_id: identifier of the run.
            force_config: accept a checkpoint created with another configuration.
            accept_unsigned: accept an unsigned 0.5.0 checkpoint, without audit key only.
        """
        if self.store is None:
            raise CheckpointError("resume requires a checkpoint store (checkpoints=...)")
        saved = self.store.load(run_id)
        if saved is None:
            raise CheckpointError(f"unknown run {run_id!r}")
        if saved.get("format") not in (CHECKPOINT_FORMAT, CHECKPOINT_FORMAT_V1):
            raise CheckpointError("unknown checkpoint format")
        self._check_audit_key(saved)
        self._check_integrity(saved, accept_unsigned)
        if saved["config_hash"] != self._config.fingerprint and not force_config:
            raise CheckpointError(
                "the configuration changed since this checkpoint (force_config=True, "
                "CLI --force-config, to override)"
            )
        return self._restore(saved)

    def _check_integrity(self, saved: Mapping[str, Any], accept_unsigned: bool) -> None:
        """Refuse an altered checkpoint (0.5.1, SecOps M3 then N3).

        The text must match its fingerprint, and the whole checkpoint its ``mac``: HMAC
        with the audit key (an attacker without the key cannot forge it), plain SHA-256
        without key (detects corruption and naive edits only: a
        :class:`~petri_decide.errors.CheckpointIntegrityWarning` says so at each resume).
        An unsigned 0.5.0 checkpoint (``checkpoint@1``) is always refused with an audit
        key (a signed checkpoint rewritten as ``@1`` would bypass the signature), and
        accepted without key only with ``accept_unsigned=True``.
        """
        if saved.get("format") == CHECKPOINT_FORMAT_V1:
            if self._hasher.keyed:
                raise CheckpointError(
                    "unsigned checkpoint (petri-decide 0.5.0 format) refused: an audit key "
                    "is configured, and a signed checkpoint rewritten in this format would "
                    "bypass its signature; finish the 0.5.0 runs with 0.5.0, or restart them"
                )
            if not accept_unsigned:
                raise CheckpointError(
                    "unsigned checkpoint (petri-decide 0.5.0 format): its integrity cannot "
                    "be checked; resume it with accept_unsigned=True (CLI --accept-unsigned) "
                    "if you trust its storage"
                )
            _warn_integrity(saved, "unsigned 0.5.0 checkpoint accepted (accept_unsigned=True)")
            return
        if not saved.get("redacted"):
            expected = saved.get("text_hash")
            if (
                not isinstance(expected, str)
                or self._hasher.text(str(saved.get("text"))) != expected
            ):
                raise CheckpointError(
                    "the checkpoint text does not match its fingerprint (input_hash / "
                    "text_hash): checkpoint altered, resumption refused"
                )
        mac = saved.get("mac")
        if not isinstance(mac, str) or not hmac.compare_digest(
            mac, self._hasher.checkpoint_mac(saved)
        ):
            raise CheckpointError(
                "invalid checkpoint signature (mac): checkpoint altered, or signed with "
                "another audit key; resumption refused"
            )
        if not self._hasher.keyed:
            _warn_integrity(saved, "checkpoint resumed without audit key")

    def _check_audit_key(self, saved: Mapping[str, Any]) -> None:
        """Refuse to extend an audit chain with another key (unverifiable afterwards)."""
        if "audit_chain" not in saved:  # 0.3.0 checkpoint: no chaining to extend
            return
        before, now = saved.get("audit_key_id"), self._hasher.key_id
        if before == now:
            return
        if now is None:
            hint = (
                "this run was started with an audit key, but none is configured: "
                f"set the same key ({DEFAULT_AUDIT_KEY_ENV} or audit_key=) before resuming"
            )
        elif before is None:
            hint = (
                "this run was started without an audit key: resume it without a key "
                f"({DEFAULT_AUDIT_KEY_ENV} not set, or audit_key_env=None)"
            )
        else:
            hint = "this run was started with another audit key: resume it with the same key"
        raise CheckpointError(hint)

    def _restore(self, saved: Mapping[str, Any]) -> RunState:
        """Rebuild the state of a run from a checkpoint (``CheckpointError`` if incomplete)."""
        try:
            decisions = [_decision(d) for d in saved["decisions"]]
            marking = {p: int(saved["marking"].get(p, 0)) for p in self._config.net.places}
            task = Task(
                run_id=str(saved["run_id"]),
                text=str(saved["text"]),
                data=dict(decode(saved["data"], models=self._models)),
                output=decode(saved["output"], models=self._models),
                outputs=dict(decode(saved["outputs"], models=self._models)),
                errors=[str(e) for e in saved["errors"]],
            )
            return RunState(
                task=task,
                marking=marking,
                input_hash=str(saved["input_hash"]),
                path=[str(p) for p in saved["path"]],
                decisions=decisions,
                fires=int(saved["fires"]),
                calls=int(saved["calls"]),
                seq=int(saved["seq"]),
                # 0.3.0 checkpoint (without reservation): at most one step of events may have
                # been emitted after the save; skip a block so that nothing is reused.
                seq_reserved=int(saved.get("seq_reserved", int(saved["seq"]) + self._seq_block)),
                last_hash=saved.get("last_hash"),
                finished=bool(saved["finished"]),
                final_state=saved.get("final_state"),
                last_failure=saved.get("last_failure"),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise CheckpointError(f"incomplete checkpoint ({type(exc).__name__}: {exc})") from None

    # -- claims --------------------------------------------------------------------

    @contextmanager
    def claim(self, run_id: str) -> Iterator[None]:
        """Claim ``run_id`` during the run.

        A second simultaneous execution fails (``RunLockedError``) before any processing.
        """
        store = self.store
        key = (None if store is None else id(store), run_id)
        with _ACTIVE_RUNS_LOCK:
            if key in _ACTIVE_RUNS:
                raise RunLockedError(locked_message(run_id, "in this process"))
            _ACTIVE_RUNS.add(key)
        try:
            claims = store if isinstance(store, SupportsClaims) else None
            if claims is not None:
                claims.claim(run_id)
            try:
                yield
            finally:
                if claims is not None:
                    claims.release(run_id)
        finally:
            with _ACTIVE_RUNS_LOCK:
                _ACTIVE_RUNS.discard(key)

    # -- retention -----------------------------------------------------------------

    def apply_retention(self) -> None:
        """Start the purge of old finished checkpoints in the background (``retention``).

        At most once a minute and one purge at a time; the request thread does not wait
        for it (0.5.1, RevueCode m5).
        """
        if self._retention is None or not isinstance(self.store, SupportsPurge):
            return
        with self._purge_lock:
            now = time.monotonic()
            if now - self._last_purge < min(60.0, self._retention):
                return
            if self._purge_thread is not None and self._purge_thread.is_alive():
                return
            self._last_purge = now
            self._purge_thread = threading.Thread(
                target=self._purge_quietly, name="petri-retention", daemon=True
            )
            self._purge_thread.start()

    def _purge_quietly(self) -> None:
        try:
            self.purge()
        except Exception as exc:  # noqa: BLE001 (retention must never make a run fail)
            _LOG.warning("retention: cannot purge the checkpoints (%s)", type(exc).__name__)
            warnings.warn(
                f"retention: cannot purge the checkpoints ({type(exc).__name__}: {exc})",
                RuntimeWarning,
                stacklevel=2,
            )

    def purge(self) -> list[str]:
        """Purge now the finished checkpoints older than ``retention``; their ``run_id``."""
        if self._retention is None or not isinstance(self.store, SupportsPurge):
            return []
        return list(self.store.purge(self._retention, finished_only=True))

    def close(self) -> None:
        """Wait for a background purge."""
        with self._purge_lock:
            purging, self._purge_thread = self._purge_thread, None
        if purging is not None:
            purging.join()


def _decision(d: Mapping[str, Any]) -> Decision:
    """Decision saved in a checkpoint."""
    prediction_set = d.get("prediction_set")
    return Decision(
        point=d["point"],
        transition=d["transition"],
        label=d["label"],
        score=d["score"],
        reason=d["reason"],
        probabilities=dict(d["probabilities"]),
        flags=tuple(d["flags"]),
        prediction_set=tuple(prediction_set) if prediction_set is not None else None,
        content_hash=d["content_hash"],
    )


def _warn_integrity(saved: Mapping[str, Any], what: str) -> None:
    """Warn (and log) that a resumed checkpoint is not protected against tampering.

    The message names the run, says that an alteration would go unnoticed, and how to
    refuse such resumes (third round of 0.5.1, SecOps R2-3).
    """
    message = (
        f"run {saved.get('run_id')!r}: {what}: checkpoint integrity is not guaranteed "
        "(plain SHA-256, recomputable by anyone who can write the store): an alteration "
        f"of this checkpoint would not be detected; set {DEFAULT_AUDIT_KEY_ENV} to sign "
        "checkpoints, and require_audit_key=True (CLI --require-audit-key) to refuse "
        "keyless resumes"
    )
    _LOG.warning(message)
    warnings.warn(message, CheckpointIntegrityWarning, stacklevel=4)


def legacy_force(force: bool | None, force_config: bool) -> bool:
    """``force_config`` after the deprecated ``resume(force=...)`` (SecOps N3)."""
    if force is None:
        return force_config
    warnings.warn(
        "resume(force=...) is deprecated: use force_config= (modified configuration) or "
        "accept_unsigned= (unsigned 0.5.0 checkpoint, without audit key only)",
        DeprecationWarning,
        stacklevel=3,
    )
    return force_config or force
