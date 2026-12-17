"""What the audit already says about a run (ADR 0009).

Read at resumption and migration to refuse a checkpoint that the audit shows to be
earlier than the run: the run already emitted ``run_finished``, emitted events beyond
what this checkpoint could have emitted, or was already resumed from a later or equal
checkpoint generation. It also lets resumption complete a run interrupted between its
``run_finished`` event and its final checkpoint.

The events are parsed, not verified (``verify_audit`` does that): an extra event can only
make a resumption refused, never accepted. In a JSON Lines file, an unreadable line (an
event torn by a crash while it was written) is skipped; a file that cannot be read, a
line about the run that is not valid UTF-8, or a line longer than
:data:`MAX_AUDIT_LINE_BYTES` that may concern the run raises
:class:`~petri_decide.errors.AuditUnreadableError`, whose message names the file and the
line number, never its content.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any, Protocol, runtime_checkable

from ..errors import AuditUnreadableError
from .events import RUN_FINISHED, RUN_RESUMED

__all__ = [
    "MAX_AUDIT_LINE_BYTES",
    "FinishedEvent",
    "RunHistory",
    "SupportsHistory",
    "merge_histories",
    "run_history",
    "summarize",
]

MAX_AUDIT_LINE_BYTES = 4 * 1024 * 1024
"""Longest audit line (bytes, end of line excluded) read by the history lookup: 4 MiB.

An event of petri-decide is a few hundred bytes (fingerprints, not contents). A longer
line is read in bounded chunks only to look for the run's identifier: if it is there,
the line may be the run's ``run_finished``, so resumption is refused
(:class:`~petri_decide.errors.AuditUnreadableError`) rather than skipping it, which
could accept a checkpoint the audit shows to be earlier; otherwise the line cannot be an
event of this run and is skipped."""

_CHUNK = 64 * 1024


@dataclass(frozen=True)
class FinishedEvent:
    """The ``run_finished`` event of a run, as read in its audit."""

    seq: int
    hash: str | None
    prev_hash: str | None
    final_state: str | None
    calls: int | None
    event: Mapping[str, Any] | None = field(default=None, compare=False, repr=False)
    """The event as read, to check its hash with the audit key before trusting it."""


@dataclass(frozen=True)
class RunHistory:
    """Summary of the events of one run found in the audit."""

    finished: bool = False
    """A ``run_finished`` of the run is recorded."""
    last_seq: int = 0
    """Highest ``seq`` recorded for the run (0: no event)."""
    resumed_generation: int | None = None
    """Highest ``checkpoint_generation`` of its ``run_resumed`` events, if any."""
    finished_count: int = 0
    """Number of ``run_finished`` events of the run (more than one: inconsistent audit)."""
    finish: FinishedEvent | None = None
    """The last ``run_finished`` event of the run, if any."""


@runtime_checkable
class SupportsHistory(Protocol):
    """Audit sink that can read back the events of a run (JSON Lines file, database).

    Resumption and migration call it to check the checkpoint against the audit; the
    ``production-strict`` profile requires it of every audit destination
    (``audit_without_history``).
    """

    def run_history(self, run_id: str) -> RunHistory | None:
        """History of ``run_id``; ``None`` when this audit holds nothing to check it against."""
        ...


class _Summary:
    def __init__(self, run_id: str) -> None:
        self.run_id = run_id
        self.finished_count = 0
        self.last_seq = 0
        self.resumed: int | None = None
        self.finish: FinishedEvent | None = None

    def add(self, event: Any) -> None:
        if not isinstance(event, dict) or event.get("run_id") != self.run_id:
            return
        seq = event.get("seq")
        seq = seq if isinstance(seq, int) and not isinstance(seq, bool) else 0
        self.last_seq = max(self.last_seq, seq)
        kind = event.get("kind")
        if kind == RUN_FINISHED:
            self.finished_count += 1
            calls = event.get("calls")
            self.finish = FinishedEvent(
                seq=seq,
                hash=_text(event.get("hash")),
                prev_hash=_text(event.get("prev_hash")),
                final_state=_text(event.get("final_state")),
                calls=calls if isinstance(calls, int) and not isinstance(calls, bool) else None,
                event=event,
            )
        extra = event.get("extra")
        generation = extra.get("checkpoint_generation") if isinstance(extra, dict) else None
        if kind == RUN_RESUMED and isinstance(generation, int) and not isinstance(generation, bool):
            self.resumed = generation if self.resumed is None else max(self.resumed, generation)

    def result(self) -> RunHistory:
        return RunHistory(
            finished=self.finished_count > 0,
            last_seq=self.last_seq,
            resumed_generation=self.resumed,
            finished_count=self.finished_count,
            finish=self.finish,
        )


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def summarize(events: Iterable[Mapping[str, Any]], run_id: str) -> RunHistory:
    """History of ``run_id`` from parsed events (the events of other runs are ignored)."""
    summary = _Summary(run_id)
    for event in events:
        summary.add(event)
    return summary.result()


def merge_histories(histories: Iterable[RunHistory | None]) -> RunHistory | None:
    """One history from those of several audit destinations (``None`` if none answers)."""
    found = [history for history in histories if history is not None]
    if not found:
        return None
    resumed = [h.resumed_generation for h in found if h.resumed_generation is not None]
    finishes = [h.finish for h in found if h.finish is not None]
    return RunHistory(
        finished=any(h.finished for h in found),
        last_seq=max(h.last_seq for h in found),
        resumed_generation=max(resumed) if resumed else None,
        # The same event is usually in every destination: count it once per destination.
        finished_count=max(h.finished_count for h in found),
        finish=max(finishes, key=lambda f: f.seq) if finishes else None,
    )


def _unreadable(path: Path, exc: BaseException) -> AuditUnreadableError:
    return AuditUnreadableError(
        f"the audit file {path} cannot be read ({type(exc).__name__}): the checkpoint "
        "cannot be checked against it, nothing was resumed or migrated; make the file "
        "readable again"
    )


def _lines(stream: IO[bytes], path: Path, needle: bytes, run_id: str) -> Iterator[str]:
    """Lines of ``stream`` that mention the run, decoded; bounded memory per line."""
    number = 0
    while True:
        limit = MAX_AUDIT_LINE_BYTES
        line = stream.readline(limit + 1)
        if not line:
            return
        number += 1
        if len(line) > limit and not line.endswith(b"\n"):
            mentions, tail = needle in line, line[-len(needle) :]
            while not line.endswith(b"\n"):
                line = stream.readline(_CHUNK)
                if not line:
                    break
                mentions = mentions or needle in tail + line
                tail = line[-len(needle) :]
            if mentions:
                raise AuditUnreadableError(
                    f"line {number} of the audit file {path} exceeds {limit} bytes and may "
                    f"concern run {run_id!r} (it may be its run_finished): the checkpoint "
                    "cannot be checked, nothing was resumed or migrated"
                )
            continue
        if needle not in line:  # cheap filter before decoding and parsing
            continue
        try:
            yield line.decode("utf-8")
        except UnicodeDecodeError:
            if not line.endswith(b"\n"):
                continue  # last line torn by a crash while it was written
            raise AuditUnreadableError(
                f"line {number} of the audit file {path} is not valid UTF-8 and mentions "
                f"run {run_id!r}: the checkpoint cannot be checked, nothing was resumed or "
                "migrated"
            ) from None


def run_history(paths: Iterable[Path], run_id: str) -> RunHistory | None:
    """History of ``run_id`` in the existing files of ``paths``; ``None`` if none exists."""
    found = False
    summary = _Summary(run_id)
    needle = json.dumps(run_id, ensure_ascii=False).encode("utf-8")
    for path in paths:
        try:
            stream = path.open("rb")
        except FileNotFoundError:
            continue
        except OSError as exc:
            if isinstance(exc, PermissionError) and path.is_dir():
                # Windows reports a directory opened for reading as PermissionError.
                exc = IsADirectoryError(exc.errno, exc.strerror, str(path))
            raise _unreadable(path, exc) from None
        found = True
        with stream:
            try:
                for text in _lines(stream, path, needle, run_id):
                    try:
                        summary.add(json.loads(text))
                    except ValueError:
                        continue  # torn or foreign line: it records nothing
            except OSError as exc:
                raise _unreadable(path, exc) from None
    return summary.result() if found else None
