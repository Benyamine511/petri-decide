"""Characterization tests for ``verify_audit``: pin every branch before refactoring.

Each case builds a small chain by hand and checks the full result (errors, warnings,
runs, file mode), so that a refactoring that changes any message or ordering fails here.
"""

from __future__ import annotations

import pytest

from petri_decide import verify_audit
from petri_decide.audit.chain import AuditHasher
from petri_decide.execution.secrets import Secret

KEY = "characterization-key-0123456789"


@pytest.fixture(autouse=True)
def _no_ambient_key(monkeypatch):
    monkeypatch.delenv("PETRI_AUDIT_KEY", raising=False)


def _event(hasher, run_id, seq, kind, prev, **extra):
    data = {"run_id": run_id, "seq": seq, "kind": kind, "prev_hash": prev, "input_hash": "x"}
    data.update(extra)
    data["hash"] = hasher.event_hash(data)
    return data


def _chain(hasher, run_id, kinds, start=1, prev=None):
    events = []
    for offset, kind in enumerate(kinds):
        event = _event(hasher, run_id, start + offset, kind, prev)
        prev = event["hash"]
        events.append(event)
    return events


PLAIN = AuditHasher(None)
KEYED = AuditHasher(Secret(KEY))
LIMITS = verify_audit([], key_env=None).warnings[-1]


def _check(events, **kwargs):
    kwargs.setdefault("key_env", None)
    return verify_audit(events, **kwargs)


def test_empty_source():
    report = _check([])
    assert report.errors == ("no event",)
    assert report.warnings == (LIMITS,)
    assert report.file_mode == "inconnu" and not report.ok and report.events == 0


def test_invalid_fields():
    report = _check([{"run_id": 1, "seq": 1, "kind": "run_started"}])
    assert report.errors == ("event 1: fields run_id, seq or kind missing or invalid",)
    assert report.runs == {} and report.events == 1


def test_unchained_event():
    report = _check([{"run_id": "r", "seq": 1, "kind": "run_started"}])
    assert report.errors[0].startswith("event 1 (run 'r', seq 1): unchained event")
    assert report.runs == {"r": "incomplet"}


def test_unknown_hash_format():
    event = _event(PLAIN, "r", 1, "run_started", None)
    event["hash"] = "md5:abc"
    report = _check([event], allow_incomplete=True)
    assert report.errors == ("event 1 (run 'r', seq 1): unknown fingerprint format",)
    assert report.warnings == (
        "run 'r' incomplete (last event: run_started)",
        LIMITS,
    )


def test_run_started_with_wrong_seq():
    events = [_event(PLAIN, "r", 2, "run_started", None)]
    events += _chain(PLAIN, "r", ["run_finished"], start=3, prev=events[0]["hash"])
    report = _check(events)
    assert report.errors == (
        "event 1 (run 'r', seq 2): run_started must open the chain (seq 1, without prev)",
    )


def test_first_event_resumed_without_prev_is_accepted():
    events = _chain(PLAIN, "r", ["run_resumed", "run_finished"])
    report = _check(events)
    assert report.ok, report.errors
    assert report.file_mode == "sha256"


def test_missing_start():
    events = _chain(PLAIN, "r", ["decision", "run_finished"])
    report = _check(events)
    assert report.errors == (
        "event 1 (run 'r', seq 1): start of the run missing (run_started deleted?)",
    )


def test_resumed_attached_to_unknown_event():
    events = _chain(PLAIN, "r", ["run_started", "decision"])
    events.append(_event(PLAIN, "r", 3, "run_resumed", "sha256:unknown"))
    events += _chain(PLAIN, "r", ["run_finished"], start=4, prev=events[-1]["hash"])
    report = _check(events)
    assert report.errors == ("event 3 (run 'r', seq 3): run_resumed attached to an unknown event",)


def test_resumed_on_last_event_is_not_an_interruption():
    events = _chain(PLAIN, "r", ["run_started", "decision", "run_resumed", "run_finished"])
    report = _check(events)
    assert report.ok and report.interrupted == {}


def test_resumed_from_earlier_checkpoint_counts_interrupted_events():
    events = _chain(PLAIN, "r", ["run_started", "decision", "fired"])
    resumed = _event(PLAIN, "r", 4, "run_resumed", events[0]["hash"])
    events.append(resumed)
    events += _chain(PLAIN, "r", ["run_finished"], start=5, prev=resumed["hash"])
    report = _check(events)
    assert report.ok, report.errors
    assert report.interrupted == {"r": 2}
    assert report.warnings[0] == (
        "run 'r': 2 event(s) of a step interrupted then replayed at resumption "
        "(their possible end cannot be verified)"
    )


def test_resumed_without_prev_after_events_counts_all():
    events = _chain(PLAIN, "r", ["run_started", "decision"])
    resumed = _event(PLAIN, "r", 3, "run_resumed", None)
    events.append(resumed)
    events += _chain(PLAIN, "r", ["run_finished"], start=4, prev=resumed["hash"])
    report = _check(events)
    assert report.interrupted == {"r": 2}


def test_order_gap_link_duplicate_and_input_hash():
    events = _chain(PLAIN, "r", ["run_started", "decision"])
    events.append(dict(events[1]))  # duplicate (same seq: order error)
    gap = _event(PLAIN, "r", 5, "fired", "sha256:wrong", input_hash="y")
    events.append(gap)
    report = _check(events)
    assert report.errors == (
        "event 3 (run 'r', seq 2): duplicate event",
        "event 3 (run 'r', seq 2): invalid order (previous seq 2)",
        "event 4 (run 'r', seq 5): expected seq 3 (deleted event(s)?)",
        "event 4 (run 'r', seq 5): prev_hash does not match the previous event",
        "event 4 (run 'r', seq 5): input_hash differs from the rest of the run",
        "run 'r' incomplete (last event: fired): truncated file or run running/interrupted",
    )


def test_tampered_plain_and_keyed_events():
    plain = _chain(PLAIN, "p", ["run_started", "run_finished"])
    plain[1]["extra"] = 1
    report = _check(plain)
    assert report.errors == ("event 2 (run 'p', seq 2): invalid fingerprint (modified event)",)
    keyed = _chain(KEYED, "k", ["run_started", "run_finished"])
    keyed[1]["extra"] = 1
    report = _check(keyed, key=KEY)
    assert report.errors == (
        "event 2 (run 'k', seq 2): invalid signature (modified event or other key)",
    )
    assert report.file_mode == "hmac-sha256" and report.keyed


def test_signed_file_without_key_reports_once():
    keyed = _chain(KEYED, "k", ["run_started", "run_finished"])
    report = _check(keyed, key_env="SOME_ENV")
    assert report.errors == (
        "audit signed with HMAC but no key given: set SOME_ENV (or --key-env) to authenticate it",
    )
    assert report.key_missing and report.warnings == (LIMITS,)
    report = _check(keyed)
    assert "PETRI_AUDIT_KEY" in report.errors[0]


def test_plain_event_with_key_is_downgrade_and_mixed_mode():
    keyed = _chain(KEYED, "k", ["run_started", "run_finished"])
    plain = _chain(PLAIN, "p", ["run_started", "run_finished"])
    report = _check(keyed + plain, key=KEY)
    assert report.file_mode == "mixte"
    assert report.errors == (
        "event 3 (run 'p', seq 1): unsigned event although a key is given (downgrade?)",
        "event 4 (run 'p', seq 2): unsigned event although a key is given (downgrade?)",
    )
    assert report.runs == {"k": "terminé", "p": "terminé"}


def test_unkeyed_warning_only_for_plain_files():
    plain = _chain(PLAIN, "p", ["run_started", "run_finished"])
    report = _check(plain)
    assert len(report.warnings) == 2 and report.warnings[0].startswith(
        "SHA-256 chaining without key"
    )
    assert report.to_dict()["file_mode"] == "sha256"
