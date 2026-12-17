"""Chaining of audit events and verification of an audit file.

Each event carries ``prev_hash`` (fingerprint of the previous event of the same run,
absent for the first one) and ``hash`` (fingerprint of the event itself, computed on its
canonical JSON representation without the ``hash`` field). Deleting, modifying,
reordering or truncating the events of a run breaks the chain: :func:`verify_audit`
detects it.

* **With an audit key** (``PETRI_AUDIT_KEY`` variable by default, or ``audit_key=``),
  the fingerprints are HMAC-SHA256 (``hmac-sha256:`` prefix): without the key, nobody can
  recompute a valid chain. The content fingerprints (``input_hash``, ``content_hash``,
  ``output_hash``, ``error_hash``) are HMACs too: a short request can no longer be
  recovered by trying a dictionary of texts.
* **Without a key** (default), chaining uses SHA-256 (``sha256:`` prefix): it detects
  accidents and naive edits, but **not** someone able to rewrite the whole file, who can
  recompute the whole chain. Since 0.6.0 no content fingerprint is written without a key
  (``input_hash`` is ``"unkeyed"``; ``content_hash``, ``output_hash`` and ``error_hash``
  are absent): a plain SHA-256 of a phone number is found back by enumeration.
* **Across runs** (0.6.0), each ``run_started`` carries the orchestrator instance
  (``extra.instance``, random) and its run counter (``extra.instance_seq``): deleting a
  whole run, or copying a run into another file, leaves a gap that :func:`verify_audit`
  reports. Since the second round of 0.6.0, the ``run_started`` of an instance are
  emitted in the order of their number (runs moved out of order are refused), and
  :class:`~petri_decide.JsonlAuditSink` keeps the head of each instance in ``FILE.head``:
  the last runs deleted (tail truncation) are reported. Limit: a rollback of both the
  file and its head to an earlier state is not detectable; copy the head to a
  write-once storage if that matters.

The key never appears in an event, an error message, a ``repr`` or the provenance; only
derived subkeys (HMAC of the key) are used in the computations.

The run statuses (``"terminé"``, ``"incomplet"``) and file modes (``"mixte"``,
``"inconnu"``) of :class:`AuditVerification` are machine-readable values of the JSON
output, kept unchanged since 0.4.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from enum import StrEnum
from pathlib import Path
from typing import Any

from ..errors import ConfigError
from ..execution.secrets import Secret
from ..persistence.formats import check_format, format_name
from ._key_strength import estimated_key_bits
from .events import RUN_FINISHED, RUN_RESUMED, RUN_STARTED, AuditEvent
from .hashing import canonical_json as _canonical_json
from .hashing import canonical_payload

__all__ = [
    "DEFAULT_AUDIT_KEY_ENV",
    "MIN_KEY_BITS",
    "MIN_KEY_LENGTH",
    "RECOMMENDED_KEY_BITS",
    "UNKEYED",
    "AuditHasher",
    "AuditVerification",
    "FileMode",
    "RunStatus",
    "canonical_json",
    "estimated_key_bits",
    "resolve_audit_key",
    "verify_audit",
]

DEFAULT_AUDIT_KEY_ENV = "PETRI_AUDIT_KEY"
"""Environment variable read by default for the audit key."""

MIN_KEY_LENGTH = 16
MIN_KEY_BITS = 64
"""Below this estimated entropy, a key is refused (``"k" * 32``: 0 bit), 0.6.0.

Since the second round of 0.6.0 the estimate discounts sequences, keyboard rows, runs,
repeated blocks and common words (``"abcd…"``, ``"azerty…"``, ``"0123…"``,
``"password…"``)."""
RECOMMENDED_KEY_BITS = 128
"""Below this estimate, ``doctor`` warns; ``secrets.token_urlsafe(32)`` gives about 200."""
UNKEYED = "unkeyed"
"""``input_hash`` written without audit key (0.6.0): no reversible fingerprint."""
_PLAIN = "sha256:"
_KEYED = "hmac-sha256:"


def canonical_json(value: Any) -> str:
    """Canonical JSON (sorted keys, no spaces): basis of the chaining fingerprints.

    Since 0.6.0 the compact form of :func:`petri_decide.audit.hashing.canonical_json`:
    ``TypeError`` for a value without canonical form (0.5.0 used ``repr``), ``ValueError``
    for ``NaN`` or an infinity.
    """
    return _canonical_json(value, compact=True)


def resolve_audit_key(
    key: str | Secret | None, key_env: str | None = DEFAULT_AUDIT_KEY_ENV
) -> Secret | None:
    """Given key, otherwise the ``key_env`` environment variable if set, otherwise ``None``.

    A key that is too short, or whose estimated entropy is below ``MIN_KEY_BITS`` (0.6.0),
    is refused with a message that does not contain its value.

    Args:
        key: given key (takes precedence).
        key_env: environment variable read otherwise (``None``: none).
    """
    secret: Secret
    if isinstance(key, Secret):
        secret, origin = key, "audit_key"
    elif key:
        secret, origin = Secret(key), "audit_key"
    elif key_env and os.environ.get(key_env):
        secret, origin = Secret(os.environ[key_env]), key_env
    else:
        return None
    advice = (
        'for example the output of `python -c "import secrets; print(secrets.token_urlsafe(32))"`'
    )
    if len(secret.reveal()) < MIN_KEY_LENGTH:
        raise ConfigError(
            f"audit key too short ({origin}): use at least {MIN_KEY_LENGTH} random "
            f"characters, {advice}"
        )
    bits = estimated_key_bits(secret.reveal())
    if bits < MIN_KEY_BITS:
        raise ConfigError(
            f"audit key too weak ({origin}): estimated entropy {math.floor(bits)} bits, at "
            f"least {MIN_KEY_BITS} required (repeated characters or blocks, sequence such as "
            f"abcd or 0123, keyboard row, common word such as password?); use a random "
            f"key, {advice}"
        )
    return secret


class AuditHasher:
    """Compute the audit fingerprints: SHA-256 without key, HMAC-SHA256 with a key.

    Args:
        key: audit key; ``None``: plain SHA-256.
    """

    __slots__ = ("_chain_key", "_checkpoint_key", "_content_key", "_key_id")

    def __init__(self, key: Secret | None = None) -> None:
        self._chain_key: bytes | None = None
        self._content_key: bytes | None = None
        self._checkpoint_key: bytes | None = None
        self._key_id: str | None = None
        if key is not None:
            raw = key.reveal().encode("utf-8")
            # Derived subkeys: the key itself is not used in any exposed computation.
            self._chain_key = hmac.new(raw, b"petri-decide/chain", "sha256").digest()
            self._content_key = hmac.new(raw, b"petri-decide/content", "sha256").digest()
            self._checkpoint_key = hmac.new(raw, b"petri-decide/checkpoint", "sha256").digest()
            self._key_id = hmac.new(raw, b"petri-decide/key-id", "sha256").hexdigest()[:16]

    @property
    def keyed(self) -> bool:
        """``True`` if an audit key is used (HMAC)."""
        return self._chain_key is not None

    @property
    def algorithm(self) -> str:
        """``"hmac-sha256"`` or ``"sha256"``."""
        return "hmac-sha256" if self.keyed else "sha256"

    @property
    def key_id(self) -> str | None:
        """Non-secret identifier of the key (to refuse a resumption with another key)."""
        return self._key_id

    def __repr__(self) -> str:
        return f"AuditHasher({self.algorithm})"

    @staticmethod
    def _digest(key: bytes | None, payload: str) -> str:
        data = payload.encode("utf-8")
        if key is None:
            return _PLAIN + hashlib.sha256(data).hexdigest()
        return _KEYED + hmac.new(key, data, "sha256").hexdigest()

    def text(self, text: str) -> str:
        """Fingerprint of a text (identical to ``sha256_text`` without key)."""
        return self._digest(self._content_key, text)

    def value(self, value: Any) -> str:
        """Fingerprint of a value (identical to ``stable_hash`` without key).

        Raises ``TypeError`` for a value without canonical form (see ``hashing``).
        """
        return self._digest(self._content_key, canonical_payload(value))

    def event_hash(self, event: Mapping[str, Any]) -> str:
        """Chaining fingerprint of an event (JSON representation, without ``hash``)."""
        body = {k: v for k, v in event.items() if k != "hash"}
        return self._digest(self._chain_key, canonical_json(body))

    def checkpoint_mac(self, state: Mapping[str, Any]) -> str:
        """Signature of a checkpoint (0.6.0): every field except ``mac``.

        Computed on the JSON form (what the stores keep), so that a reloaded checkpoint
        gives the same value.
        """
        body = json.loads(json.dumps({k: v for k, v in state.items() if k != "mac"}))
        return self._digest(self._checkpoint_key, canonical_json(body))

    def fingerprint_text(self, text: str) -> str | None:
        """Content fingerprint for the audit: HMAC with a key, ``None`` without (0.6.0)."""
        return self.text(text) if self.keyed else None

    def fingerprint_value(self, value: Any) -> str | None:
        """Like :meth:`fingerprint_text` for a value (``TypeError`` if not canonical)."""
        payload = canonical_payload(value)  # TypeError even without key: reported
        return self._digest(self._content_key, payload) if self.keyed else None

    def seal(self, event: AuditEvent) -> AuditEvent:
        """Return ``event`` completed with its ``key_id`` (with a key, 0.6.0) and ``hash``."""
        if self._key_id is not None:
            event = replace(event, key_id=self._key_id)
        return replace(event, hash=self.event_hash(event.to_dict()))


# -- verification --------------------------------------------------------------------


class RunStatus(StrEnum):
    """Status of a run in :class:`AuditVerification` (0.6.0, RevueCode S1).

    English names, serialized values kept since 0.4: ``FINISHED == "terminé"``,
    ``INCOMPLETE == "incomplet"``.
    """

    FINISHED = "terminé"
    INCOMPLETE = "incomplet"


class FileMode(StrEnum):
    """Fingerprints found in an audit file (0.6.0; values kept since 0.4)."""

    HMAC = "hmac-sha256"
    SHA256 = "sha256"
    MIXED = "mixte"
    UNKNOWN = "inconnu"


@dataclass(frozen=True)
class AuditVerification:
    """Result of :func:`verify_audit`."""

    ok: bool
    keyed: bool
    events: int
    runs: Mapping[str, str]
    """``{run_id: RunStatus}`` (``"terminé"`` / ``"incomplet"``: finished / incomplete)."""
    errors: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    interrupted: Mapping[str, int] = field(default_factory=dict)
    """Number of events of interrupted then replayed steps, per run."""
    file_mode: str = FileMode.UNKNOWN
    """Fingerprints found in the file: ``"hmac-sha256"`` (signed), ``"sha256"`` (chained
    without signature), ``"mixte"`` (mixed) or ``"inconnu"`` (unknown); values kept since
    0.4. ``keyed`` tells whether the verification had a key."""
    key_missing: bool = False
    """True if the file is signed but no key was given to verify it."""
    key_ids: tuple[str, ...] = ()
    """Identifiers of the keys that signed the events (``key_id``, 0.6.0), sorted."""

    def summary(self) -> str:
        """Readable summary: status, file content and whether a key was used."""
        if self.ok:
            status = "INTACT"
        elif self.key_missing and len(self.errors) == 1:
            status = "NOT AUTHENTICATED (key missing)"
        else:
            status = "ALTERED OR INVALID"
        lines = [
            f"Audit {status}: {self.events} event(s), {len(self.runs)} run(s); " + self._mode_text()
        ]
        lines += [f"  ✗ {e}" for e in self.errors]
        lines += [f"  ⚠ {w}" for w in self.warnings]
        return "\n".join(lines)

    def _mode_text(self) -> str:
        if self.file_mode == "hmac-sha256":
            if self.keyed:
                return "file signed with HMAC-SHA256, verified with key"
            return "file signed with HMAC-SHA256, signatures NOT verified (no key given)"
        if self.file_mode == "sha256":
            if self.keyed:
                return "file chained with SHA-256 without signature, although a key is given"
            return "file chained with SHA-256 without signature, verified without key"
        if self.file_mode == "mixte":
            return "mixed HMAC-SHA256 / SHA-256 fingerprints (inconsistent file)"
        return "no recognized fingerprint"

    def to_dict(self) -> dict[str, Any]:
        """JSON representation."""
        return {
            "ok": self.ok,
            "keyed": self.keyed,
            "events": self.events,
            "runs": dict(self.runs),
            "errors": list(self.errors),
            "warnings": list(self.warnings),
            "interrupted": dict(self.interrupted),
            "file_mode": self.file_mode,
            "key_missing": self.key_missing,
            "key_ids": list(self.key_ids),
        }


_UNKEYED_WARNING = (
    "SHA-256 chaining without key: detects accidental or partial alterations, but not a "
    "complete rewrite of the file by someone who recomputes the chain; "
    f"set {DEFAULT_AUDIT_KEY_ENV} for HMAC fingerprints"
)
_LIMITS_WARNING = (
    "deleting a whole run is not detectable in a file (chaining per run): "
    "compare the list of runs with your source of truth if needed"
)
_TAIL_WARNING = (
    "no head checked: the last runs of an orchestrator instance can be cut off without a "
    "trace (tail truncation); JsonlAuditSink keeps FILE.head (pass head= for a copied "
    "file), and a copy on a write-once storage also covers a rollback"
)
_HEAD_WARNING = (
    "head checked: a rollback of both the file and its head to an earlier state is not "
    "detectable; copy the head to a write-once storage if that matters"
)
_HEAD_FORMAT = "petri-decide/audit-head@1"
AUDIT_FORMAT = format_name("audit", 1)
"""Format of the audit events, declared in the ``extra`` of each ``run_started`` (with
the ``writer``); a run without it was written by 0.8.1 or earlier (same format)."""


@dataclass
class _RunTrack:
    seen: dict[str, int] = field(default_factory=dict)  # hash -> seq
    last_hash: str | None = None
    last_seq: int = 0
    last_kind: str = ""
    input_hash: str | None = None
    interrupted: int = 0
    finished: bool = False
    resumed_generation: int | None = None


def _iter_source(
    source: str | Path | Iterable[AuditEvent | Mapping[str, Any]],
    errors: list[str],
) -> Iterable[tuple[str, dict[str, Any]]]:
    if isinstance(source, str | Path):
        path = Path(source)
        with path.open(encoding="utf-8") as handle:
            for number, line in enumerate(handle, start=1):
                if not line.strip():
                    continue
                try:
                    data = json.loads(line)
                except json.JSONDecodeError:
                    errors.append(f"line {number}: invalid JSON (truncated or modified line)")
                    continue
                if not isinstance(data, dict):
                    errors.append(f"line {number}: a JSON object is expected")
                    continue
                yield f"line {number}", data
        return
    for number, item in enumerate(source, start=1):
        data = item.to_dict() if isinstance(item, AuditEvent) else dict(item)
        yield f"event {number}", data


def verify_audit(
    source: str | Path | Iterable[AuditEvent | Mapping[str, Any]],
    *,
    key: str | Secret | None = None,
    keys: Iterable[str | Secret] = (),
    key_env: str | None = DEFAULT_AUDIT_KEY_ENV,
    allow_incomplete: bool = False,
    head: str | Path | Mapping[str, Any] | None = None,
    ordered: bool = True,
) -> AuditVerification:
    """Verify the integrity of an audit: JSON Lines file or sequence of events.

    Per run (runs can be interleaved): each event must have an exact fingerprint,
    ``prev_hash`` must designate the previous event, the ``seq`` must follow each other (a
    gap is only allowed right before ``run_resumed``), the first event is ``run_started``
    and, unless ``allow_incomplete=True``, the last one is ``run_finished``.
    ``run_resumed`` can attach to an earlier event (last checkpoint): the events of the
    interrupted step are then reported as warnings.

    The key is ``key``, otherwise the ``key_env`` variable (``PETRI_AUDIT_KEY``) if it is
    set. With a key, an unsigned event (``sha256:``) is an error (downgrade). Without a
    key, a signed file cannot be authenticated (error).

    Args:
        source: path of a JSON Lines file, or sequence of events (``AuditEvent`` or
            ``dict``).
        key: audit key (``str`` or :class:`Secret`).
        keys: other audit keys (0.6.0, key rotation): each signed event is checked with
            the key whose identifier it carries (``key_id``); an event of 0.5.0 (without
            ``key_id``) is accepted if one of the keys verifies it.
        key_env: variable read if ``key`` is absent (``None``: never).
        allow_incomplete: accept a run without ``run_finished`` (running or interrupted).
        head: head of the audit written by :class:`~petri_decide.JsonlAuditSink` (path
            or content); by default ``FILE.head`` next to a file ``source``, if present.
            The runs numbered up to the head must be in the source (tail truncation).
        ordered: the source is in emission order (JSON Lines file, ``MemoryAuditSink``):
            the runs of an instance must appear in the order of their number. ``False``
            for an export sorted otherwise (SQL ``ORDER BY run_id, seq``): the order is
            then not checked (warning); the signed numbers still give the real order.

    Example:
        >>> import petri_decide
        >>> from petri_decide import MemoryAuditSink, verify_audit
        >>> sink = MemoryAuditSink()
        >>> workflow = petri_decide.load(
        ...     petri_decide.example_config(), audit=sink, audit_key_env=None
        ... )
        >>> _ = workflow.run("Résume ce paragraphe.")
        >>> verify_audit(sink.events, key_env=None).ok
        True
    """
    secret = resolve_audit_key(key, key_env)
    hashers = [AuditHasher(secret)] if secret is not None else []
    for other in keys:
        resolved = resolve_audit_key(other, None)
        if resolved is not None:
            hashers.append(AuditHasher(resolved))
    state = _AuditCheck(
        hashers[0] if hashers else AuditHasher(),
        key_env,
        by_id={h.key_id: h for h in hashers if h.key_id is not None},
        ordered=ordered,
    )
    for where, data in _iter_source(source, state.errors):
        state.check_event(where, data)
    state.load_head(source, head)
    return state.result(allow_incomplete)


@dataclass
class _AuditCheck:
    """State of one :func:`verify_audit` pass: per-run tracks, counters, findings."""

    hasher: AuditHasher
    key_env: str | None
    by_id: dict[str, AuditHasher] = field(default_factory=dict)
    plain: AuditHasher = field(default_factory=AuditHasher)
    key_ids: set[str] = field(default_factory=set)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    tracks: dict[str, _RunTrack] = field(default_factory=dict)
    instances: dict[str, list[tuple[int, str]]] = field(default_factory=dict)
    started_hashes: dict[tuple[str, int], str] = field(default_factory=dict)
    head: Mapping[str, Any] | None = None
    ordered: bool = True
    count: int = 0
    missing_key_reported: bool = False
    signed_events: int = 0
    plain_events: int = 0

    def check_event(self, where: str, data: Mapping[str, Any]) -> None:
        """Checks one event: fields, hash, then order and links within its run."""
        self.count += 1
        run_id = data.get("run_id")
        seq = data.get("seq")
        kind = data.get("kind")
        if not isinstance(run_id, str) or not isinstance(seq, int) or not isinstance(kind, str):
            self.errors.append(f"{where}: fields run_id, seq or kind missing or invalid")
            return
        label = f"{where} (run {run_id!r}, seq {seq})"
        track = self.tracks.setdefault(run_id, _RunTrack())
        claimed = data.get("hash")
        if not isinstance(claimed, str):
            self.errors.append(f"{label}: unchained event (no hash; audit older than 0.4.0?)")
            return
        self._check_hash(label, claimed, data)
        self._check_links(label, track, claimed, data.get("prev_hash"), seq, kind)
        input_hash = data.get("input_hash")
        if track.input_hash is None:
            track.input_hash = input_hash
        elif input_hash != track.input_hash:
            self.errors.append(f"{label}: input_hash differs from the rest of the run")
        if kind == RUN_STARTED:
            self._note_instance(label, run_id, data.get("extra"), claimed)
            self._check_audit_format(label, data.get("extra"))
        elif kind == RUN_RESUMED:
            self._check_resumed_generation(label, track, data.get("extra"))
        if kind == RUN_FINISHED:
            track.finished = True
        track.seen[claimed] = seq
        track.last_hash = claimed
        track.last_seq = max(track.last_seq, seq)
        track.last_kind = kind

    def _check_audit_format(self, label: str, extra: Any) -> None:
        """A run written by a newer petri-decide (unknown audit format) is not verified."""
        if not isinstance(extra, Mapping) or "format" not in extra:
            return  # written by 0.8.1 or earlier: format @1
        try:
            check_format(extra, "audit", error=ValueError)
        except ValueError as exc:
            self.errors.append(f"{label}: {exc}")

    def _check_resumed_generation(self, label: str, track: _RunTrack, extra: Any) -> None:
        """Each resumption starts from a newer checkpoint than the previous one (ADR 0009).

        The checkpoint generation is signed in ``run_resumed`` (absent up to 0.8.1).
        """
        generation = extra.get("checkpoint_generation") if isinstance(extra, Mapping) else None
        if generation is None:
            return
        if isinstance(generation, bool) or not isinstance(generation, int) or generation < 0:
            self.errors.append(f"{label}: invalid checkpoint_generation {generation!r}")
            return
        before = track.resumed_generation
        if before is not None and generation <= before:
            self.errors.append(
                f"{label}: resumed from checkpoint generation {generation}, not newer than "
                f"generation {before} of an earlier resumption (outdated checkpoint)"
            )
        track.resumed_generation = generation

    def _note_instance(self, label: str, run_id: str, extra: Any, claimed: str) -> None:
        """Record the instance counter of a ``run_started`` (0.6.0, cross-run chain)."""
        if not isinstance(extra, Mapping) or "instance" not in extra:
            return  # audit written before 0.6.0
        instance, number = extra.get("instance"), extra.get("instance_seq")
        if not isinstance(instance, str) or isinstance(number, bool) or not isinstance(number, int):
            self.errors.append(f"{label}: invalid instance or instance_seq")
            return
        started = self.instances.setdefault(instance, [])
        if self.ordered and started and number < started[-1][0]:
            self.errors.append(
                f"{label}: run number {number} of instance {instance} after number "
                f"{started[-1][0]}: runs out of order (moved? for an export sorted by "
                "run_id, pass ordered=False)"
            )
        started.append((number, run_id))
        self.started_hashes.setdefault((instance, number), claimed)

    def _check_instances(self, allow_incomplete: bool) -> None:
        """Each instance must number its runs 1, 2, 3... without gap nor duplicate."""
        for instance, started in self.instances.items():
            counts = Counter(number for number, _ in started)
            duplicates = sorted(n for n, seen in counts.items() if seen > 1)
            if duplicates:
                self.errors.append(
                    f"instance {instance}: run number(s) {duplicates} appear several times "
                    "(run copied from another audit?)"
                )
            present = set(counts)
            inside = [n for n in range(min(present), max(present) + 1) if n not in present]
            if inside:
                self.errors.append(
                    f"instance {instance}: run number(s) {inside} missing between "
                    f"{min(present)} and {max(present)} (whole run deleted?)"
                )
            if min(present) > 1:
                message = (
                    f"instance {instance}: run number(s) 1 to {min(present) - 1} missing "
                    "(earlier runs deleted, run copied from another audit, or file rotated)"
                )
                if allow_incomplete:
                    self.warnings.append(message)
                else:
                    self.errors.append(message)

    def load_head(
        self,
        source: str | Path | Iterable[AuditEvent | Mapping[str, Any]],
        head: str | Path | Mapping[str, Any] | None,
    ) -> None:
        """Read the head to compare (given, or ``FILE.head`` next to a file source)."""
        if head is None and isinstance(source, str | Path):
            beside = Path(source).with_name(Path(source).name + ".head")
            head = beside if beside.exists() else None
        if head is None:
            return
        content: Any = head
        if isinstance(head, str | Path):
            try:
                content = json.loads(Path(head).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                self.errors.append(f"audit head {Path(head).name}: unreadable")
                return
        instances = content.get("instances") if isinstance(content, Mapping) else None
        try:
            check_format(content, "audit-head", error=ValueError, unknown="unknown format")
        except ValueError as exc:
            self.errors.append(f"audit head: {exc}")
            return
        if not isinstance(instances, Mapping):
            self.errors.append("audit head: unknown format")
            return
        self.head = instances

    def _check_head(self) -> None:
        """The runs numbered up to the head of each instance must be present (tail)."""
        for instance, entry in (self.head or {}).items():
            number = entry.get("instance_seq") if isinstance(entry, Mapping) else None
            if isinstance(number, bool) or not isinstance(number, int) or number < 1:
                self.errors.append(f"audit head: invalid entry for instance {instance}")
                continue
            present = {n for n, _ in self.instances.get(str(instance), [])}
            last = max(present, default=0)
            if last < number:
                missing = list(range(last + 1, number + 1))
                shown = str(missing) if len(missing) <= 10 else f"{last + 1} to {number}"
                self.errors.append(
                    f"instance {instance}: run number(s) {shown} missing at the end of the "
                    f"file, compared with the audit head (last runs deleted?)"
                )
                continue
            if self.started_hashes.get((str(instance), number)) != entry.get("hash"):
                self.errors.append(
                    f"instance {instance}: run number {number} does not match the audit "
                    "head (different hash): file or head altered"
                )
            if last > number:
                self.warnings.append(
                    f"instance {instance}: runs after number {number} are not in the audit "
                    "head (interruption between the event and the head?)"
                )

    def _check_hash(self, label: str, claimed: str, data: Mapping[str, Any]) -> None:
        """1. The event hash: signed (HMAC) or plain (SHA-256), and consistent with the key."""
        if claimed.startswith(_KEYED):
            self.signed_events += 1
            if not self.by_id:
                if not self.missing_key_reported:
                    self.errors.append(
                        f"audit signed with HMAC but no key given: set "
                        f"{self.key_env or DEFAULT_AUDIT_KEY_ENV} (or --key-env) to "
                        "authenticate it"
                    )
                    self.missing_key_reported = True
            else:
                self._check_signature(label, claimed, data)
        elif claimed.startswith(_PLAIN):
            self.plain_events += 1
            if self.by_id:
                self.errors.append(f"{label}: unsigned event although a key is given (downgrade?)")
            elif not hmac.compare_digest(claimed, self.plain.event_hash(data)):
                self.errors.append(f"{label}: invalid fingerprint (modified event)")
        else:
            self.errors.append(f"{label}: unknown fingerprint format")

    def _check_signature(self, label: str, claimed: str, data: Mapping[str, Any]) -> None:
        """HMAC of a signed event, with the key named by its ``key_id`` (0.6.0, S6)."""
        key_id = data.get("key_id")
        if isinstance(key_id, str):
            self.key_ids.add(key_id)
            hasher = self.by_id.get(key_id)
            if hasher is None:
                self.errors.append(
                    f"{label}: signed with key id {key_id}, not among the given keys "
                    "(key rotation: pass the old key too)"
                )
                return
            candidates = [hasher]
        else:  # written before 0.6.0: any of the given keys
            candidates = list(self.by_id.values())
        if not any(hmac.compare_digest(claimed, h.event_hash(data)) for h in candidates):
            self.errors.append(f"{label}: invalid signature (modified event or other key)")

    def _check_links(
        self, label: str, track: _RunTrack, claimed: str, prev: Any, seq: int, kind: str
    ) -> None:
        """2. Order, continuity and links with the previous event of the same run."""
        first = not track.seen and track.last_seq == 0
        if track.finished:
            self.errors.append(
                f"{label}: event after run_finished (the run had already finished: "
                "resumed from an outdated checkpoint, or events added afterwards)"
            )
        if claimed in track.seen:
            self.errors.append(f"{label}: duplicate event")
        if first:
            self._check_first(label, prev, seq, kind)
        elif seq <= track.last_seq:
            self.errors.append(f"{label}: invalid order (previous seq {track.last_seq})")
        elif kind == RUN_RESUMED:
            self._check_resumed(label, track, prev)
        else:
            if seq != track.last_seq + 1:
                self.errors.append(
                    f"{label}: expected seq {track.last_seq + 1} (deleted event(s)?)"
                )
            if prev != track.last_hash:
                self.errors.append(f"{label}: prev_hash does not match the previous event")

    def _check_first(self, label: str, prev: Any, seq: int, kind: str) -> None:
        if kind == RUN_STARTED:
            if seq != 1 or prev is not None:
                self.errors.append(
                    f"{label}: run_started must open the chain (seq 1, without prev)"
                )
        elif not (kind == RUN_RESUMED and prev is None):
            self.errors.append(f"{label}: start of the run missing (run_started deleted?)")

    def _check_resumed(self, label: str, track: _RunTrack, prev: Any) -> None:
        if prev is not None and prev not in track.seen:
            self.errors.append(f"{label}: run_resumed attached to an unknown event")
        elif prev != track.last_hash:
            # Resumed from an earlier checkpoint: the interrupted step is replayed.
            anchor = -1 if prev is None else track.seen[prev]
            track.interrupted += sum(1 for s in track.seen.values() if s > anchor)

    def _summarize_runs(
        self, allow_incomplete: bool
    ) -> tuple[dict[str, RunStatus], dict[str, int]]:
        runs: dict[str, RunStatus] = {}
        interrupted: dict[str, int] = {}
        for run_id, track in self.tracks.items():
            done = track.last_kind == RUN_FINISHED
            runs[run_id] = RunStatus.FINISHED if done else RunStatus.INCOMPLETE
            if track.interrupted:
                interrupted[run_id] = track.interrupted
                self.warnings.append(
                    f"run {run_id!r}: {track.interrupted} event(s) of a step interrupted then "
                    "replayed at resumption (their possible end cannot be verified)"
                )
            if not done:
                message = f"run {run_id!r} incomplete (last event: {track.last_kind or '-'})"
                if allow_incomplete:
                    self.warnings.append(message)
                else:
                    self.errors.append(message + ": truncated file or run running/interrupted")
        return runs, interrupted

    def _file_mode(self) -> FileMode:
        if self.signed_events and self.plain_events:
            return FileMode.MIXED
        if self.signed_events:
            return FileMode.HMAC
        if self.plain_events:
            return FileMode.SHA256
        return FileMode.UNKNOWN

    def result(self, allow_incomplete: bool) -> AuditVerification:
        """Final checks (complete runs, warnings) and the verification result."""
        runs, interrupted = self._summarize_runs(allow_incomplete)
        self._check_instances(allow_incomplete)
        self._check_head()
        if self.count == 0:
            self.errors.append("no event")
        if not self.by_id and self.plain_events:
            # Only for files really chained without a key (a signed file checked without a
            # key is already an explicit error).
            self.warnings.append(_UNKEYED_WARNING)
        if not self.ordered:
            self.warnings.append(
                "order of the runs not checked (ordered=False): the signed run numbers "
                "(extra.instance_seq) give their real order"
            )
        if self.head is not None:
            self.warnings.append(_HEAD_WARNING)
        else:
            self.warnings.append(_TAIL_WARNING if self.instances else _LIMITS_WARNING)
        return AuditVerification(
            ok=not self.errors,
            keyed=bool(self.by_id),
            events=self.count,
            runs=runs,
            errors=tuple(self.errors),
            warnings=tuple(self.warnings),
            interrupted=interrupted,
            file_mode=self._file_mode(),
            key_missing=self.missing_key_reported,
            key_ids=tuple(sorted(self.key_ids)),
        )
