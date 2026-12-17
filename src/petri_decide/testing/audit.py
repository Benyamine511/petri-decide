"""Contract of the audit sinks."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..audit.events import RUN_FINISHED, RUN_STARTED, AuditEvent, AuditSink
from ..audit.history import SupportsHistory
from ._base import (
    CANARY,
    SYNTHETIC_REQUEST,
    Contract,
    check,
    check_equal,
    example_orchestrator,
    present,
    run_threads,
)
from .stores import AUDIT_KEY

__all__ = ["AuditSinkContract"]

_COMPARED = ("run_id", "seq", "kind", "hash", "prev_hash", "final_state")
"""Fields every sink must keep as they were emitted."""


def _events(run_id: str, count: int) -> list[AuditEvent]:
    """Synthetic chained events of one run, from run_started to run_finished."""
    events = []
    previous = None
    for seq in range(1, count + 1):
        kind = RUN_STARTED if seq == 1 else RUN_FINISHED if seq == count else "decision"
        digest = f"{run_id}-hash-{seq}"
        events.append(
            AuditEvent(
                run_id=run_id,
                seq=seq,
                ts=1_700_000_000.0 + seq,
                kind=kind,
                input_hash="synthetic-input-hash",
                config_hash="synthetic-config-hash",
                final_state="deployed" if kind == RUN_FINISHED else None,
                calls=1 if kind == RUN_FINISHED else None,
                prev_hash=previous,
                hash=digest,
            )
        )
        previous = digest
    return events


def _close(sink: Any) -> None:
    close = getattr(sink, "close", None)
    if callable(close):
        close()


class AuditSinkContract(Contract):
    """Contract of an ``AuditSink`` (and of ``SupportsHistory`` when implemented).

    Implement :meth:`make_sink`, and :meth:`read_back` (the events the sink recorded, as
    dictionaries) for the checks that read the audit back; without it they are skipped.
    """

    def make_sink(self, directory: Path) -> AuditSink:
        """The sink to check, keeping its data in ``directory`` if it uses files."""
        raise NotImplementedError("make_sink(directory) returns the sink to check")

    def read_back(self, sink: AuditSink, directory: Path) -> list[dict[str, Any]]:
        """The events recorded by ``sink``, in the order it keeps them."""
        self.skip("read_back() not implemented: the recorded events cannot be checked")

    def test_the_sink_follows_the_protocol(self) -> None:
        with self.workspace() as directory:
            sink = self.make_sink(directory)
            check(isinstance(sink, AuditSink), "isinstance(sink, AuditSink)")
            _close(sink)

    def test_events_are_kept_in_order_with_their_fields(self) -> None:
        with self.workspace() as directory:
            sink = self.make_sink(directory)
            emitted = _events("run-1", 5)
            for event in emitted:
                sink.emit(event)
            recorded = self.read_back(sink, directory)
            _close(sink)
            check_equal(len(recorded), len(emitted))
            for event, found in zip(emitted, recorded, strict=True):
                expected = {k: v for k, v in event.to_dict().items() if k in _COMPARED}
                check_equal({k: found.get(k) for k in expected}, expected)

    def test_concurrent_emits_are_all_kept_whole_and_in_order_per_run(self) -> None:
        with self.workspace() as directory:
            sink = self.make_sink(directory)

            def work(index: int) -> None:
                for event in _events(f"run-{index}", 20):
                    sink.emit(event)

            check_equal(run_threads(8, work), [])
            recorded = self.read_back(sink, directory)
            _close(sink)
            check_equal(len(recorded), 8 * 20)
            for index in range(8):
                seqs = [e.get("seq") for e in recorded if e.get("run_id") == f"run-{index}"]
                check_equal(seqs, list(range(1, 21)))

    def test_close_can_be_called_twice(self) -> None:
        with self.workspace() as directory:
            sink = self.make_sink(directory)
            if not callable(getattr(sink, "close", None)):
                self.skip("sink without close()")
            sink.emit(_events("run-1", 1)[0])
            _close(sink)
            _close(sink)

    def test_the_run_history_matches_the_events(self) -> None:
        with self.workspace() as directory:
            sink = self.make_sink(directory)
            if not isinstance(sink, SupportsHistory):
                _close(sink)
                self.skip(
                    "sink without run_history (optional; production-strict requires it: "
                    "audit_without_history)"
                )
            unknown = sink.run_history("run-1")
            check(
                unknown is None or (not unknown.finished and unknown.last_seq == 0),
                "unknown is None or (not unknown.finished and unknown.last_seq == 0)",
            )
            for event in _events("run-1", 5) + _events("other-run", 7):
                sink.emit(event)
            history = present(sink.run_history("run-1"), "the run history")
            _close(sink)
            check(history.finished and history.last_seq == 5, "finished, last seq 5")
            check_equal(history.finished_count, 1)
            finish = present(history.finish, "the run_finished event")
            check(finish.seq == 5 and finish.final_state == "deployed", "seq 5, deployed")
            check_equal(finish.prev_hash, "run-1-hash-4")

    def test_an_orchestrated_run_is_recorded_without_content(self) -> None:
        with self.workspace() as directory:
            sink = self.make_sink(directory)
            orch = example_orchestrator(audit=[sink], audit_key=AUDIT_KEY, audit_key_env=None)
            check(
                orch.run(SYNTHETIC_REQUEST, run_id="conformance-run").ok,
                'orch.run(SYNTHETIC_REQUEST, run_id="conformance-run").ok',
            )
            recorded = self.read_back(sink, directory)
            _close(sink)
            kinds = [e.get("kind") for e in recorded]
            check(
                kinds[0] == RUN_STARTED and kinds[-1] == RUN_FINISHED,
                "kinds[0] == RUN_STARTED and kinds[-1] == RUN_FINISHED",
            )
            check_equal([e.get("seq") for e in recorded], list(range(1, len(recorded) + 1)))
            check(
                CANARY not in json.dumps(recorded, default=str),
                "CANARY not in json.dumps(recorded, default=str)",
            )
