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
    assert report.errors == ("aucun événement",)
    assert report.warnings == (LIMITS,)
    assert report.file_mode == "inconnu" and not report.ok and report.events == 0


def test_invalid_fields():
    report = _check([{"run_id": 1, "seq": 1, "kind": "run_started"}])
    assert report.errors == ("événement 1 : champs run_id, seq ou kind absents ou invalides",)
    assert report.runs == {} and report.events == 1


def test_unchained_event():
    report = _check([{"run_id": "r", "seq": 1, "kind": "run_started"}])
    assert report.errors[0].startswith("événement 1 (run 'r', seq 1) : événement non chaîné")
    assert report.runs == {"r": "incomplet"}


def test_unknown_hash_format():
    event = _event(PLAIN, "r", 1, "run_started", None)
    event["hash"] = "md5:abc"
    report = _check([event], allow_incomplete=True)
    assert report.errors == ("événement 1 (run 'r', seq 1) : format d'empreinte inconnu",)
    assert report.warnings == (
        "run 'r' incomplet (dernier événement : run_started)",
        LIMITS,
    )


def test_run_started_with_wrong_seq():
    events = [_event(PLAIN, "r", 2, "run_started", None)]
    events += _chain(PLAIN, "r", ["run_finished"], start=3, prev=events[0]["hash"])
    report = _check(events)
    assert report.errors == (
        "événement 1 (run 'r', seq 2) : run_started doit ouvrir la chaîne (seq 1, sans prev)",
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
        "événement 1 (run 'r', seq 1) : début du run manquant (run_started supprimé ?)",
    )


def test_resumed_attached_to_unknown_event():
    events = _chain(PLAIN, "r", ["run_started", "decision"])
    events.append(_event(PLAIN, "r", 3, "run_resumed", "sha256:unknown"))
    events += _chain(PLAIN, "r", ["run_finished"], start=4, prev=events[-1]["hash"])
    report = _check(events)
    assert report.errors == (
        "événement 3 (run 'r', seq 3) : run_resumed rattaché à un événement inconnu",
    )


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
        "run 'r' : 2 événement(s) d'un pas interrompu puis rejoué à la reprise "
        "(leur fin éventuelle n'est pas vérifiable)"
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
        "événement 3 (run 'r', seq 2) : événement dupliqué",
        "événement 3 (run 'r', seq 2) : ordre invalide (seq précédent 2)",
        "événement 4 (run 'r', seq 5) : seq attendu 3 (événement(s) supprimé(s) ?)",
        "événement 4 (run 'r', seq 5) : prev_hash ne correspond pas à l'événement précédent",
        "événement 4 (run 'r', seq 5) : input_hash différent du reste du run",
        "run 'r' incomplet (dernier événement : fired) : fichier tronqué ou run en "
        "cours/interrompu",
    )


def test_tampered_plain_and_keyed_events():
    plain = _chain(PLAIN, "p", ["run_started", "run_finished"])
    plain[1]["extra"] = 1
    report = _check(plain)
    assert report.errors == (
        "événement 2 (run 'p', seq 2) : empreinte invalide (événement modifié)",
    )
    keyed = _chain(KEYED, "k", ["run_started", "run_finished"])
    keyed[1]["extra"] = 1
    report = _check(keyed, key=KEY)
    assert report.errors == (
        "événement 2 (run 'k', seq 2) : signature invalide (événement modifié ou autre clé)",
    )
    assert report.file_mode == "hmac-sha256" and report.keyed


def test_signed_file_without_key_reports_once():
    keyed = _chain(KEYED, "k", ["run_started", "run_finished"])
    report = _check(keyed, key_env="SOME_ENV")
    assert report.errors == (
        "audit signé HMAC mais aucune clé fournie : définissez SOME_ENV (ou --key-env) pour "
        "l'authentifier",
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
        "événement 3 (run 'p', seq 1) : événement non signé alors qu'une clé est fournie "
        "(rétrogradation ?)",
        "événement 4 (run 'p', seq 2) : événement non signé alors qu'une clé est fournie "
        "(rétrogradation ?)",
    )
    assert report.runs == {"k": "terminé", "p": "terminé"}


def test_unkeyed_warning_only_for_plain_files():
    plain = _chain(PLAIN, "p", ["run_started", "run_finished"])
    report = _check(plain)
    assert len(report.warnings) == 2 and report.warnings[0].startswith("chaînage SHA-256")
    assert report.to_dict()["file_mode"] == "sha256"
