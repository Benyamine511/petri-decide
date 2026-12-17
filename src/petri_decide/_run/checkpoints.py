"""Checkpoints of the runs: save, integrity, restore, claims and retention (internal)."""

from __future__ import annotations

import hmac
import logging
import threading
import time
import warnings
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager, nullcontext
from datetime import timedelta
from typing import Any

from .._version import __version__
from ..audit.chain import DEFAULT_AUDIT_KEY_ENV, AuditHasher
from ..audit.events import AuditSink
from ..audit.history import FinishedEvent, RunHistory, SupportsHistory, merge_histories
from ..config.loader import WorkflowConfig
from ..errors import (
    CheckpointError,
    CheckpointIntegrityWarning,
    ConfigError,
    StaleCheckpointError,
)
from ..execution.task import Task
from ..persistence.codec import decode, encode
from ..persistence.coordination import (
    DEFAULT_LEASE_TTL,
    LeaseKeeper,
    RunCoordinator,
    StoreClaimCoordinator,
    check_ttl,
)
from ..persistence.formats import check_format, format_name, writer
from ..persistence.store import (
    CheckpointStore,
    SupportsFreshness,
    SupportsPurge,
    check_run_id,
    parse_duration,
)
from ..routing.gate import Decision
from .state import RunState

__all__ = [
    "CHECKPOINT_FORMAT",
    "CHECKPOINT_FORMAT_V1",
    "CHECKPOINT_FORMAT_V2",
    "FRESHNESS_FORMAT",
    "CheckpointManager",
    "check_retention",
    "legacy_force",
]

# Current format: adds format_version, writer and the monotonic generation (ADR 0005,
# ADR 0009). The 0.6.0 to 0.8.1 format (@2) and the 0.5.0 one (@1) are still read.
CHECKPOINT_FORMAT = format_name("checkpoint", 3)
CHECKPOINT_FORMAT_V2 = format_name("checkpoint", 2)
FRESHNESS_FORMAT = format_name("checkpoint-freshness", 1)
# 0.5.0 format, without signature: resumable only without audit key, with
# accept_unsigned=True (second round of 0.6.0, SecOps N3).
CHECKPOINT_FORMAT_V1 = "petri-decide/checkpoint@1"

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
        audit: audit sinks of the orchestrator; those that can read back a run
            (:class:`~petri_decide.audit.history.SupportsHistory`: JSON Lines file,
            database) are read at resumption and migration to refuse a checkpoint the
            audit shows to be earlier than the run (ADR 0009).
        strict: ``production-strict`` profile: a checkpoint written by 0.8.1 or earlier
            is resumed only once migrated.
        coordinator: run coordinator (leases, fencing tokens, generations, ADR 0003);
            ``None``: the store's run lock, as in 0.8.1 (:class:`StoreClaimCoordinator`).
        lease_ttl: time to live of a run's lease, in seconds.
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
        audit: Sequence[AuditSink] = (),
        strict: bool = False,
        coordinator: RunCoordinator | None = None,
        lease_ttl: float = DEFAULT_LEASE_TTL,
    ) -> None:
        self.store = store
        self.coordinator = coordinator
        # One mechanism: the given coordinator, or the store's run lock seen as one.
        self._claims: RunCoordinator = coordinator or StoreClaimCoordinator(store)
        self._lease_ttl = check_ttl(lease_ttl, "lease_ttl")
        self._keepers: dict[str, LeaseKeeper] = {}
        self._histories = tuple(s for s in audit if isinstance(s, SupportsHistory))
        self._strict = strict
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
        keeper = self._keepers.get(state.run_id)
        generation = state.generation + 1
        with nullcontext() if keeper is None else keeper.fenced(generation):
            self._write(state, generation)

    def _write(self, state: RunState, generation: int) -> None:
        """Checkpoint and freshness records of ``generation`` (under the run's lease)."""
        if self.store is None:  # pragma: no cover (checked by save)
            return
        fresh = self.store if isinstance(self.store, SupportsFreshness) else None
        if fresh is not None and generation == 1:
            # Created before the first checkpoint: a checkpoint whose record is missing
            # is then never a legitimate state (crash between the two included).
            fresh.save_freshness(state.run_id, self._freshness_record(state.run_id, 0, False))
        # Each checkpoint reserves a block of seq covering at least a complete step.
        state.seq_reserved = max(state.seq_reserved, state.seq + self._seq_block)
        task = state.task
        redact = state.finished and not self._keep_finished_data
        if redact:  # raw data not kept once the run is finished
            task = Task(run_id=task.run_id, text="")
        checkpoint: dict[str, Any] = {
            "format": CHECKPOINT_FORMAT,
            "format_version": 3,
            "writer": writer(),
            "petri_decide": __version__,
            "config_hash": self._config.fingerprint,
            "generation": generation,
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
        if state.migrated_from is not None:
            checkpoint["migrated_from"] = state.migrated_from
        checkpoint["mac"] = self._hasher.checkpoint_mac(checkpoint)
        self.store.save(state.run_id, checkpoint)
        state.generation = generation
        if fresh is not None:
            # Written after the checkpoint: a crash in between leaves a record one
            # generation behind, which accepts the checkpoint just written.
            record = self._freshness_record(state.run_id, generation, state.finished)
            fresh.save_freshness(state.run_id, record)

    def _freshness_record(self, run_id: str, generation: int, finished: bool) -> dict[str, Any]:
        """Signed freshness record (same key as the checkpoints, distinct format)."""
        record: dict[str, Any] = {
            "format": FRESHNESS_FORMAT,
            "format_version": 1,
            "writer": writer(),
            "run_id": run_id,
            "generation": generation,
            "finished": finished,
            "audit_key_id": self._hasher.key_id,
        }
        record["mac"] = self._hasher.checkpoint_mac(record)
        return record

    def load(
        self,
        run_id: str,
        *,
        force_config: bool = False,
        accept_unsigned: bool = False,
        migrating: bool = False,
    ) -> RunState:
        """State of a saved run, after the format, audit key, integrity and config checks.

        Args:
            run_id: identifier of the run.
            force_config: accept a checkpoint created with another configuration.
            accept_unsigned: accept an unsigned 0.5.0 checkpoint, without audit key only.
            migrating: called by :meth:`migrate` (a legacy checkpoint is accepted under
                the ``production-strict`` profile).
        """
        if self.store is None:
            raise CheckpointError("resume requires a checkpoint store (checkpoints=...)")
        saved = self.store.load(run_id)
        if saved is None:
            raise CheckpointError(f"unknown run {run_id!r}")
        version = check_format(saved, "checkpoint", error=CheckpointError)
        if version < 3 and self._strict and not migrating:
            raise CheckpointError(
                f"run {run_id!r}: checkpoint written by petri-decide 0.8.1 or earlier "
                f"({saved.get('format')}): the production-strict profile resumes only "
                "migrated checkpoints; run petri-decide migrate-checkpoints CONFIG "
                "--checkpoints DIR --audit FILE (or Orchestrator.migrate_checkpoints()) "
                "first"
            )
        self._check_audit_key(saved)
        self._check_integrity(saved, accept_unsigned)
        if saved["config_hash"] != self._config.fingerprint and not force_config:
            raise CheckpointError(
                "the configuration changed since this checkpoint (force_config=True, "
                "CLI --force-config, to override)"
            )
        state = self._restore(_migrate(saved, version))
        if state.run_id != run_id:
            raise CheckpointError(
                f"the checkpoint stored as {run_id!r} belongs to run {state.run_id!r}, "
                f"not {run_id!r}: checkpoint copied or renamed; resumption refused"
            )
        unrecorded = self._check_freshness(state)
        finish = self._check_audit(state)
        if finish is not None:
            # Interrupted between its run_finished and its final checkpoint: the run is
            # complete; write that checkpoint, nothing executed nor emitted.
            state.finished = True
            state.final_state = finish.final_state
            state.seq = finish.seq
            state.last_hash = finish.hash
            self.save(state)
            _LOG.info("run %r completed from its audit (final checkpoint missing)", run_id)
        elif unrecorded and isinstance(self.store, SupportsFreshness):
            # Run of 0.8.1 or earlier touched for the first time: protected from now on.
            record = self._freshness_record(run_id, state.generation, state.finished)
            keeper = self._keepers.get(run_id)
            with nullcontext() if keeper is None else keeper.fenced():
                self.store.save_freshness(run_id, record)
        return state

    def _history(self, run_id: str) -> RunHistory | None:
        """What the audit destinations that can read back a run say about it."""
        return merge_histories(sink.run_history(run_id) for sink in self._histories)

    def _check_audit(self, state: RunState) -> FinishedEvent | None:
        """Refuse a checkpoint that the audit shows to be earlier than the run.

        Covers what the freshness record cannot: a run without record (written by 0.8.1
        or earlier) and a checkpoint restored together with its record. Returns the
        ``run_finished`` event when the run was interrupted right after it, before its
        final checkpoint (see :meth:``_completion``). Not covered: an audit restored to the
        same earlier point, a rotated audit file no longer configured, an audit
        destination that cannot read back a run (ADR 0009).
        """
        history = self._history(state.run_id)
        if history is None or state.finished:
            return None
        run_id = state.run_id
        restart = "Restore the latest checkpoint, or restart the work under a new run_id"
        if history.finished:
            if history.finish is not None and not self._sealed(history.finish):
                cause = (
                    "does not verify with the audit key (hash): the audit was modified or "
                    "written with another key"
                    if self._hasher.key_id is not None
                    else "does not match its hash (no audit key is configured: plain "
                    "SHA-256): the audit was modified, or written with a key that is not "
                    "configured now"
                )
                raise CheckpointError(
                    f"run {run_id!r}: the run_finished event of its audit {cause}; "
                    "resumption refused. Check it with petri-decide audit-verify"
                )
            finish = self._completion(state, history)
            if finish is not None:
                return finish
            raise StaleCheckpointError(
                f"run {run_id!r}: already finished according to its audit (run_finished "
                f"recorded), while this checkpoint is not finished and is not the one "
                f"written just before that event: it is earlier than the run; resumption "
                f"refused. {restart}"
            )
        if history.last_seq > state.seq_reserved:
            raise StaleCheckpointError(
                f"run {run_id!r}: checkpoint behind its audit (events up to seq "
                f"{history.last_seq} recorded, this checkpoint covers up to seq "
                f"{state.seq_reserved}) according to its audit: a later checkpoint was "
                f"written; resumption refused. {restart}"
            )
        resumed = history.resumed_generation
        if resumed is not None and state.generation <= resumed:
            raise StaleCheckpointError(
                f"run {run_id!r}: checkpoint generation {state.generation} does not advance "
                f"past the generation {resumed} already resumed according to its audit; "
                f"resumption refused. {restart}"
            )
        return None

    def _sealed(self, finish: FinishedEvent) -> bool:
        """True if the event's hash is the one the audit key gives (HMAC with a key).

        Without a key, the plain SHA-256 is checked: anyone can recompute it, as for the
        unsigned checkpoints of that mode.
        """
        if finish.event is None or finish.hash is None:
            return False
        return hmac.compare_digest(finish.hash, self._hasher.event_hash(finish.event))

    def _completion(self, state: RunState, history: RunHistory) -> FinishedEvent | None:
        """The run_finished event, if this checkpoint is the one written just before it.

        The run emits ``run_finished`` before its final checkpoint (the audit records what
        happened before the state says so). After a crash in between, the checkpoint
        has the final marking and the event follows it directly: same ``calls``, the next
        ``seq``, chained on the last event of the checkpoint (``prev_hash``), the final state
        of its marking, no later event and no resumption from this generation or a later
        one. Anything else means the checkpoint is earlier than the run.
        """
        finish, net = history.finish, self._config.net
        if (
            finish is None
            or history.finished_count != 1
            or finish.seq != history.last_seq
            or finish.seq != state.seq + 1
            or finish.seq > state.seq_reserved
            or finish.prev_hash is None
            or finish.prev_hash != state.last_hash
            or finish.calls != state.calls
            or not net.is_final(state.marking)
            or finish.final_state != net.final_state(state.marking)
        ):
            return None
        resumed = history.resumed_generation
        if resumed is not None and resumed >= state.generation:
            return None
        return finish

    def _check_freshness(self, state: RunState) -> bool:
        """Refuse a checkpoint older than the run's freshness record (ADR 0009).

        The record is written after each checkpoint. A store without records (custom
        store without :class:`~petri_decide.persistence.SupportsFreshness`) cannot
        refuse an earlier checkpoint here; the audit check and ``verify_audit`` remain.
        Returns ``True`` for a run saved by 0.8.1 or earlier that has no record yet.
        """
        fresh = self.store if isinstance(self.store, SupportsFreshness) else None
        if fresh is None:
            return False
        run_id = state.run_id
        record = fresh.load_freshness(run_id)
        if record is None:
            if state.generation > 0:
                raise StaleCheckpointError(
                    f"run {run_id!r}: the freshness record of this checkpoint is missing "
                    "(it is written with every checkpoint since the format checkpoint@3): "
                    "its freshness cannot be checked, resumption refused; restore the "
                    "record with the latest checkpoint, or restart the work under a new "
                    "run_id"
                )
            return True  # run saved by 0.8.1 or earlier, never touched since
        check_format(record, "checkpoint-freshness", error=CheckpointError)
        mac = record.get("mac")
        if (
            record.get("run_id") != run_id
            or not isinstance(mac, str)
            or not hmac.compare_digest(mac, self._hasher.checkpoint_mac(record))
        ):
            raise StaleCheckpointError(
                f"run {run_id!r}: invalid freshness record (altered, copied from another "
                "run, or signed with another audit key): resumption refused"
            )
        known, finished = record.get("generation"), record.get("finished")
        if isinstance(known, bool) or not isinstance(known, int) or not isinstance(finished, bool):
            raise StaleCheckpointError(f"run {run_id!r}: invalid freshness record content")
        if state.generation < known or (finished and not state.finished):
            done = ", and the run is finished" if finished else ""
            raise StaleCheckpointError(
                f"run {run_id!r}: outdated checkpoint (generation {state.generation}, while "
                f"generation {known} was already written for this run{done}): an earlier "
                "copy of the checkpoint was put back, or only part of the store was "
                "restored; resumption refused. Restore the latest checkpoint, or restart "
                "the work under a new run_id"
            )
        return False

    def migrate_all(
        self,
        run_ids: Iterable[str] | None = None,
        *,
        accept_unsigned: bool = False,
        allow_unchecked: bool = False,
    ) -> list[str]:
        """Migrate the checkpoints of ``run_ids`` (default: every run of the store).

        Each run is claimed during its migration (a run in progress raises
        :class:`~petri_decide.errors.RunLockedError`); see :meth:`migrate`. A checkpoint
        that the audit shows to be earlier than its run is left as is: the others are
        migrated, then :class:`~petri_decide.errors.StaleCheckpointError` lists the
        refused ones. Returns the ``run_id`` of the rewritten checkpoints.
        """
        if self.store is None:
            raise CheckpointError("no checkpoint store configured")
        migrated: list[str] = []
        refused: dict[str, str] = {}
        for run_id in self.store.list_runs() if run_ids is None else list(run_ids):
            with self.claim(check_run_id(run_id)):
                try:
                    done = self.migrate(
                        run_id, accept_unsigned=accept_unsigned, allow_unchecked=allow_unchecked
                    )
                except StaleCheckpointError as exc:
                    refused[run_id] = str(exc)
                    continue
                if done:
                    migrated.append(run_id)
        if refused:
            details = "; ".join(refused.values())
            raise StaleCheckpointError(
                f"{len(refused)} checkpoint(s) refused, left unmigrated: "
                f"{', '.join(refused)} ({details}); {len(migrated)} migrated: "
                f"{', '.join(migrated) or 'none'}"
            )
        return migrated

    def migrate(
        self, run_id: str, *, accept_unsigned: bool = False, allow_unchecked: bool = False
    ) -> bool:
        """Rewrite a checkpoint written in an older format in the current one.

        The checkpoint goes through every check of a resumption (format, audit key,
        integrity, configuration, freshness, audit) and is saved again as
        ``checkpoint@3`` with ``migrated_from``; a freshness record is written with it,
        so that an earlier copy of this run is refused from then on. A readable audit of
        the run (JSON Lines file or database) is required, to refuse an earlier copy put
        back before the migration; ``allow_unchecked=True`` migrates without it (warning). Returns
        ``False`` if the checkpoint is already in the current format (nothing written).
        """
        if self.store is None:
            raise CheckpointError("migration requires a checkpoint store (checkpoints=...)")
        saved = self.store.load(run_id)
        if saved is None:
            raise CheckpointError(f"unknown run {run_id!r}")
        if check_format(saved, "checkpoint", error=CheckpointError) == 3:
            return False
        if self._history(run_id) is None:
            if not allow_unchecked:
                raise CheckpointError(
                    f"run {run_id!r}: no readable audit of this run is configured (JSON "
                    "Lines file or DbApiAuditSink), so the "
                    "checkpoint cannot be checked against it before migration (an earlier "
                    "copy would become current); pass the audit (audit=JsonlAuditSink(...), "
                    "CLI --audit FILE), or allow_unchecked=True (CLI --allow-unchecked) if "
                    "the store was never restored from a copy"
                )
            message = (
                f"run {run_id!r}: checkpoint migrated, not checked against an audit "
                "(allow_unchecked=True)"
            )
            _LOG.warning(message)
            warnings.warn(message, UserWarning, stacklevel=4)
        state = self.load(run_id, accept_unsigned=accept_unsigned, migrating=True)
        self.save(state)
        return True

    def _check_integrity(self, saved: Mapping[str, Any], accept_unsigned: bool) -> None:
        """Refuse an altered checkpoint (0.6.0, SecOps M3 then N3).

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
                generation=_generation(saved),
                migrated_from=saved.get("migrated_from"),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise CheckpointError(f"incomplete checkpoint ({type(exc).__name__}: {exc})") from None

    # -- claims --------------------------------------------------------------------

    @contextmanager
    def claim(self, run_id: str) -> Iterator[None]:
        """Hold the run's lease during the run (ADR 0003).

        A second simultaneous execution fails (``RunLockedError``) before any processing.
        With a coordinator, the lease is renewed in the background and checked before
        each audit event, executor or reviewer call and checkpoint (:meth:`check`).
        """
        keeper = LeaseKeeper(
            self._claims, run_id, self._lease_ttl, background=self.coordinator is not None
        )
        self._keepers[run_id] = keeper
        try:
            yield
        finally:
            del self._keepers[run_id]
            keeper.close()

    def keeper(self, run_id: str) -> LeaseKeeper | None:
        """Lease keeper of a run held by this orchestrator, or ``None``."""
        return self._keepers.get(run_id)

    def check(self, run_id: str) -> None:
        """Raise :class:`~petri_decide.errors.LeaseLostError` if the run's lease is lost."""
        keeper = self._keepers.get(run_id)
        if keeper is not None:
            keeper.check()

    # -- retention -----------------------------------------------------------------

    def apply_retention(self) -> None:
        """Start the purge of old finished checkpoints in the background (``retention``).

        At most once a minute and one purge at a time; the request thread does not wait
        for it (0.6.0, RevueCode m5).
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


def _migrate(saved: Mapping[str, Any], version: int) -> dict[str, Any]:
    """Checkpoint of any readable format, in the shape of the current one (in memory).

    @1 (0.5.0) and @2 (0.6.0 to 0.8.1) have no generation: generation 0, which a
    freshness record of the same run always outranks. The signature was checked on the
    original before this step; nothing is rewritten on disk.
    """
    current = dict(saved)
    if version < 3:
        current.setdefault("generation", 0)
        current["migrated_from"] = str(saved.get("format"))
    return current


def _generation(saved: Mapping[str, Any]) -> int:
    """Generation of a (migrated) checkpoint: an integer >= 0."""
    generation = saved.get("generation", 0)
    if isinstance(generation, bool) or not isinstance(generation, int) or generation < 0:
        raise TypeError(f"invalid generation {generation!r}")
    return generation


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
    refuse such resumes (third round of 0.6.0, SecOps R2-3).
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


def check_retention(
    retention: str | float | timedelta | None, checkpoints: CheckpointStore | None
) -> float | None:
    """``retention`` in seconds (``None``: no purge); ``ConfigError`` if it cannot apply."""
    if retention is None:
        return None
    try:
        seconds = parse_duration(retention)
    except ValueError as exc:
        raise ConfigError(f"retention: {exc}") from None
    if not isinstance(checkpoints, SupportsPurge):
        raise ConfigError(
            "retention requires a checkpoint store able to purge "
            "(checkpoints=FileCheckpointStore(...) or MemoryCheckpointStore())"
        )
    return seconds
