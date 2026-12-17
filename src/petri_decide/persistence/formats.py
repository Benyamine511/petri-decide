"""Versioned durable formats: names, versions, writer and compatibility policy (ADR 0005).

Every durable object written by petri-decide names its format as
``"petri-decide/<kind>@<version>"`` (field ``format``). Since 0.9.0, the objects
written by this package also carry ``format_version`` (the same number, as an
integer) and ``writer`` (``"petri-decide <version>"``).

**Compatibility policy.**

- The version of a format changes only for a change that an older reader must not
  accept (a field whose meaning or check is mandatory). An optional field added without
  such a meaning keeps the version: readers ignore the fields they do not know.
- A reader accepts every version listed in :data:`FORMATS` (``readable``): the
  current one, the previous one (N-1) and, when possible, the one before (N-2). Older
  versions are migrated in memory by explicit functions; nothing is rewritten on disk
  unless the user asks for it (``Orchestrator.migrate_checkpoints``).
- A version newer than the current one (written by a more recent petri-decide) is
  refused with an error naming the writer and what to do. It is never read "as best
  as possible".
- Downgrading the package is supported only for the objects still written in a format
  that the older version reads: see ``docs/production/05-durable-formats.md``.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass

from .._version import __version__

__all__ = [
    "FORMATS",
    "FormatSpec",
    "check_format",
    "format_name",
    "parse_format",
    "writer",
]

_PREFIX = "petri-decide/"
_NAME = re.compile(r"^petri-decide/([a-z][a-z-]*)@([1-9][0-9]{0,5})$")


@dataclass(frozen=True)
class FormatSpec:
    """A durable format: its current version and the versions this package reads."""

    kind: str
    current: int
    readable: tuple[int, ...]
    description: str
    versioned_since: int | None = 1
    """First version whose objects must carry ``format_version``, equal to the version of
    the name. Older versions defined no such field: it is ignored there (the name is
    authoritative). ``None``: never required."""

    @property
    def name(self) -> str:
        """Name of the current version (``"petri-decide/<kind>@<current>"``)."""
        return format_name(self.kind, self.current)


FORMATS: dict[str, FormatSpec] = {
    spec.kind: spec
    for spec in (
        FormatSpec(
            "checkpoint",
            3,
            (1, 2, 3),
            "checkpoint of a run (@3: monotonic generation; @2: 0.6.0 to 0.8.1, signed; "
            "@1: 0.5.0, unsigned, read only without audit key and with accept_unsigned)",
            versioned_since=3,
        ),
        FormatSpec(
            "checkpoint-freshness",
            1,
            (1,),
            "freshness record of a run in a checkpoint store: last generation written",
        ),
        FormatSpec(
            "receipt",
            1,
            (1,),
            "idempotency receipt of an external effect (format_version and writer added "
            "as optional fields after 0.8.1)",
            versioned_since=2,
        ),
        FormatSpec(
            "effect",
            1,
            (1,),
            "record of an external effect: state, version, lease token, attempts, result "
            "(ADR 0004; reads 0.8.1 receipts in place)",
        ),
        FormatSpec(
            "audit",
            1,
            (1,),
            "audit events (declared in the extra of run_started; absent up to 0.8.1: @1)",
            versioned_since=None,
        ),
        FormatSpec(
            "audit-head",
            1,
            (1,),
            "head of a JSON Lines audit file (format_version and writer added as optional "
            "fields after 0.8.1)",
            versioned_since=2,
        ),
        FormatSpec(
            "conformal",
            2,
            (1, 2),
            "conformal calibration of a decision point (fingerprint traced in provenance)",
            versioned_since=None,
        ),
        FormatSpec(
            "label-bias",
            1,
            (1,),
            "label bias of a decision point (fingerprint traced in provenance)",
            versioned_since=None,
        ),
    )
}
"""Every durable format of the package, by kind."""


def format_name(kind: str, version: int | None = None) -> str:
    """Name of a format version (current version by default)."""
    number = FORMATS[kind].current if version is None else version
    return f"{_PREFIX}{kind}@{number}"


def parse_format(value: object) -> tuple[str, int] | None:
    """``(kind, version)`` of a format name, or ``None`` if it is not one."""
    if not isinstance(value, str):
        return None
    match = _NAME.match(value)
    if match is None:
        return None
    return match.group(1), int(match.group(2))


def writer() -> str:
    """Writer stamped in the durable objects: ``"petri-decide <version>"``."""
    return f"petri-decide {__version__}"


def check_format(
    data: object,
    kind: str,
    *,
    error: type[Exception] = ValueError,
    unknown: str | None = None,
) -> int:
    """Version of the durable object ``data`` (a mapping with ``format``), or an error.

    Args:
        data: the object read (its ``format``, ``format_version`` and ``writer``
            fields are used).
        kind: expected kind (key of :data:`FORMATS`).
        error: exception class raised (``CheckpointError``, ``ReceiptError``...).
        unknown: message for a missing or foreign format (default:
            ``"unknown <kind> format"``).

    Raises:
        error: unknown or foreign format, version written by a newer petri-decide,
            version too old for this package, or ``format_version`` inconsistent with
            the name.
    """
    spec = FORMATS[kind]
    raw = data.get("format") if isinstance(data, Mapping) else None
    parsed = parse_format(raw)
    if not isinstance(data, Mapping) or parsed is None or parsed[0] != kind:
        raise error(unknown or f"unknown {kind} format")
    version = parsed[1]
    if spec.versioned_since is not None and version >= spec.versioned_since:
        declared = data.get("format_version")
        if isinstance(declared, bool) or not isinstance(declared, int) or declared != version:
            raise error(
                f"inconsistent {kind} format: format {raw!r} but format_version "
                f"{declared!r} (object altered or written by a faulty tool)"
            )
    if version > spec.current:
        who = data.get("writer")
        origin = f" ({who})" if isinstance(who, str) and who else ""
        raise error(
            f"{kind} format @{version} was written by a newer petri-decide{origin}; "
            f"petri-decide {__version__} reads {kind} formats up to @{spec.current}: "
            "upgrade petri-decide where this object is read, or finish the work with the "
            "version that wrote it"
        )
    if version not in spec.readable:
        raise error(
            f"{kind} format @{version} is no longer readable by petri-decide {__version__} "
            f"(oldest readable: @{min(spec.readable)}): finish the work with an older "
            "version, or restart it"
        )
    return version
