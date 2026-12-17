"""Command line of the effect review queue: ``petri-decide effects ...`` (ADR 0004)."""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path
from typing import Any, TextIO

from ..errors import EffectTransitionError, PetriDecideError
from ..persistence.file_coordinator import FileRunCoordinator
from .records import EffectRecord
from .review import DECISIONS, ReviewQueue
from .stores import FileEffectStore

__all__ = ["add_parser", "run"]


def add_parser(sub: Any) -> None:
    """Add ``effects list|show|resolve|summary`` to the subcommands ``sub``."""
    effects = sub.add_parser("effects", help="external effects awaiting review (ADR 0004)")
    actions = effects.add_subparsers(dest="action", required=True)
    listing = actions.add_parser("list", help="effects awaiting a human decision")
    listing.add_argument("store", help="effect store directory")
    listing.add_argument("--all", action="store_true", help="every effect, any state")
    listing.add_argument("--json", action="store_true", help="result as JSON")
    show = actions.add_parser("show", help="one effect record and its history (JSON)")
    show.add_argument("store", help="effect store directory")
    show.add_argument("key", help="idempotency key")
    resolve = actions.add_parser("resolve", help="record a human decision on an effect")
    resolve.add_argument("store", help="effect store directory")
    resolve.add_argument("key", help="idempotency key")
    resolve.add_argument("--as", dest="decision", required=True, choices=sorted(DECISIONS))
    resolve.add_argument("--by", required=True, help="who decides (operator identifier)")
    resolve.add_argument("--note", default="", help="why (kept in the record; no personal data)")
    resolve.add_argument("--value", help="result of a succeeded effect, as JSON")
    resolve.add_argument(
        "--leases",
        help="run coordinator directory: resolve under the run's lease (required when "
        "the effect was written under a lease)",
    )
    summary = actions.add_parser("summary", help="counts by state, age of the oldest open")
    summary.add_argument("store", help="effect store directory")
    summary.add_argument("--json", action="store_true", help="result as JSON")
    summary.add_argument("--now", type=float, help=argparse.SUPPRESS)


def _knows_run(leases: Path, run_id: str) -> bool:
    """True if the coordinator directory holds a lease or fence file of ``run_id``."""
    return any((leases / f"{run_id}.{suffix}").exists() for suffix in ("fence", "lease"))


def _under_lease(record: EffectRecord) -> bool:
    """True if the record was written under a run coordinator's lease.

    Without a coordinator, the 0.8.1 run lock seen as a coordinator gives token 1, so the
    token alone does not tell. Records written before ``leased`` existed (``leased`` is
    ``None``) are taken as written under a lease only if their token is above 1: a first
    lease also has token 1, so such a record is not required to use ``--leases``.
    """
    if record.leased is not None:
        return record.leased
    return record.token is not None and record.token > 1


def _store(path: str) -> FileEffectStore:
    directory = Path(path)
    if not directory.is_dir():
        raise PetriDecideError(f"effect store directory not found: {directory}")
    return FileEffectStore(directory)


def _row(record: EffectRecord, now: float) -> dict[str, Any]:
    return {
        "key": record.key,
        "state": record.state.value,
        "run_id": record.run_id,
        "transition": record.transition,
        "attempt": record.attempt,
        "error": record.error,
        "age_seconds": round(now - record.updated, 3),
    }


def run(args: argparse.Namespace, out: TextIO) -> int:
    """Run ``petri-decide effects <action>``."""
    store = _store(args.store)
    now = getattr(args, "now", None)
    clock = time.time if now is None else (lambda: float(now))
    queue = ReviewQueue(store, clock=clock)
    if args.action == "list":
        records = sorted(store.records(), key=lambda r: (r.updated, r.key))
        if not args.all:
            records = queue.pending()
        rows = [_row(record, clock()) for record in records]
        if args.json:
            print(json.dumps(rows, ensure_ascii=False, indent=2), file=out)
            return 0
        print(f"{len(rows)} effect(s){'' if args.all else ' awaiting review'}", file=out)
        for row in rows:
            print(
                f"  {row['key']}  {row['state']}  attempt {row['attempt']}  "
                f"error {row['error'] or '-'}  for {row['age_seconds']:g} s",
                file=out,
            )
        return 0
    if args.action == "show":
        record = store.get(args.key)
        if record is None:
            raise EffectTransitionError(f"no effect {args.key!r} in the store")
        print(json.dumps(record.to_dict(), ensure_ascii=False, indent=2), file=out)
        return 0
    if args.action == "resolve":
        value = None
        if args.value is not None:
            try:
                value = json.loads(args.value)
            except ValueError:
                raise PetriDecideError("--value must be JSON") from None
        if args.leases:
            if not Path(args.leases).is_dir():
                raise PetriDecideError(f"run coordinator directory not found: {args.leases}")
            record = store.get(args.key)
            if (
                record is not None
                and record.run_id
                and _under_lease(record)
                and not _knows_run(Path(args.leases), record.run_id)
            ):
                raise PetriDecideError(
                    f"effect {args.key!r}: {args.leases} holds no lease record of run "
                    f"{record.run_id!r}: it is not the run coordinator directory that "
                    "wrote this effect (give that directory); nothing was written"
                )
            queue.coordinator = FileRunCoordinator(args.leases)
        else:
            record = store.get(args.key)
            if record is not None and _under_lease(record):
                raise PetriDecideError(
                    f"effect {args.key!r} belongs to run {record.run_id!r}, written under a "
                    "run lease: resolve it with --leases DIR (the run coordinator "
                    "directory), so that the decision is written under the run's lease "
                    "and cannot race a worker; nothing was written"
                )
        done = queue.resolve(args.key, args.decision, by=args.by, value=value, note=args.note)
        print(f"effect {done.key!r}: {done.state} (decided by {args.by})", file=out)
        return 0
    found = queue.summary()
    if args.json:
        payload = {"counts": found.counts, "oldest_age_seconds": found.oldest_age}
        print(json.dumps(payload, ensure_ascii=False, indent=2), file=out)
        return 0
    for name, count in sorted(found.counts.items()):
        age = found.oldest_age.get(name)
        oldest = "" if age is None else f" (oldest for {age:g} s)"
        print(f"{name}: {count}{oldest}", file=out)
    return 0
