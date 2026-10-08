"""I2 : numéros de séquence d'audit uniques et croissants par run, même après une reprise.

Avant 0.3.1, l'événement était émis puis le checkpoint sauvegardé : si la sauvegarde
échouait (ou si le processus s'arrêtait entre les deux), la reprise réutilisait des
``seq`` déjà émis ; avec ``DbApiAuditSink`` (clé primaire ``(run_id, seq)``), la
reprise levait ``IntegrityError`` et le run ne pouvait plus jamais être repris.
"""

from __future__ import annotations

import sqlite3

import pytest

from helpers import TEMPLATE
from petri_decide import DbApiAuditSink, MemoryAuditSink, MemoryCheckpointStore, Orchestrator

COMPLEX = "Compare les offres A et B et recommande la meilleure."


class FlakyStore(MemoryCheckpointStore):
    """La n-ième sauvegarde échoue (disque plein simulé)."""

    def __init__(self, fail_at):
        super().__init__()
        self.saves = 0
        self.fail_at = set(fail_at)

    def save(self, run_id, state):
        self.saves += 1
        if self.saves in self.fail_at:
            raise OSError("disque plein (simulé)")
        super().save(run_id, state)


class Crash(BaseException):
    pass


def _seqs(memory, run_id):
    return [e.seq for e in memory.events if e.run_id == run_id]


def _assert_unique_increasing(seqs):
    assert seqs == sorted(seqs) and len(seqs) == len(set(seqs)), seqs


def _rows(database, run_id):
    with sqlite3.connect(database) as conn:
        return conn.execute(
            "SELECT seq, kind FROM petri_decide_audit WHERE run_id = ? ORDER BY seq", (run_id,)
        ).fetchall()


@pytest.mark.parametrize("fail_at", range(1, 9))
def test_resume_after_a_failed_checkpoint_save(tmp_path, fail_at):
    """Scénario r04 (D), quelle que soit la sauvegarde qui échoue."""
    database = tmp_path / "audit.db"
    memory = MemoryAuditSink()
    sql = DbApiAuditSink(lambda: sqlite3.connect(database))
    store = FlakyStore([fail_at])
    orch = Orchestrator(TEMPLATE, audit=[memory, sql], checkpoints=store)
    try:
        result = orch.run(COMPLEX, run_id="run-1")
    except OSError:
        if store.load("run-1") is None:  # rien n'a pu être enregistré : on relance
            result = orch.run(COMPLEX, run_id="run-1")
        else:
            result = orch.resume("run-1")  # ne doit plus lever IntegrityError
    assert result.final_state == "deployed"
    seqs = _seqs(memory, "run-1")
    _assert_unique_increasing(seqs)
    assert [s for s, _ in _rows(database, "run-1")] == seqs
    assert memory.events[-1].kind == "run_finished"
    sql.close()


def test_crash_between_emission_and_save_then_two_resumes(tmp_path):
    """Arrêt brutal après émission (relecteur en panne), deux fois de suite, puis succès."""
    database = tmp_path / "audit.db"
    memory = MemoryAuditSink()
    sql = DbApiAuditSink(lambda: sqlite3.connect(database))
    store = MemoryCheckpointStore()

    def broken(task):
        raise Crash()

    crashing = Orchestrator(TEMPLATE, audit=[memory, sql], checkpoints=store, human=broken)
    with pytest.raises(Crash):
        crashing.run(COMPLEX, run_id="r")
    with pytest.raises(Crash):
        crashing.resume("r")
    final = Orchestrator(TEMPLATE, audit=[memory, sql], checkpoints=store).resume("r")
    assert final.final_state == "deployed"
    seqs = _seqs(memory, "r")
    _assert_unique_increasing(seqs)
    assert [s for s, _ in _rows(database, "r")] == seqs
    kinds = [e.kind for e in memory.events]
    assert kinds.count("run_resumed") == 2 and kinds[-1] == "run_finished"
    sql.close()


def test_nothing_is_emitted_before_the_first_checkpoint(tmp_path):
    """Si la toute première sauvegarde échoue, aucun événement n'est émis : relancer le
    même run_id ne crée pas de doublon."""
    database = tmp_path / "audit.db"
    memory = MemoryAuditSink()
    sql = DbApiAuditSink(lambda: sqlite3.connect(database))
    store = FlakyStore([1])
    orch = Orchestrator(TEMPLATE, audit=[memory, sql], checkpoints=store)
    with pytest.raises(OSError):
        orch.run(COMPLEX, run_id="r")
    assert memory.events == [] and store.load("r") is None
    assert orch.run(COMPLEX, run_id="r").final_state == "deployed"
    _assert_unique_increasing(_seqs(memory, "r"))
    sql.close()


def test_checkpoint_written_by_0_3_0_resumes_without_reusing_seq():
    """Un checkpoint sans réservation (format 0.3.0) : la reprise saute au-delà de tout
    ``seq`` qu'une ancienne version a pu émettre après la sauvegarde."""
    memory = MemoryAuditSink()
    store = MemoryCheckpointStore()

    def broken(task):
        raise Crash()

    with pytest.raises(Crash):
        Orchestrator(TEMPLATE, audit=memory, checkpoints=store, human=broken).run(
            COMPLEX, run_id="r"
        )
    saved = store.load("r")
    saved.pop("seq_reserved", None)
    store.save("r", saved)
    emitted_before = max(_seqs(memory, "r"))
    Orchestrator(TEMPLATE, audit=memory, checkpoints=store).resume("r")
    seqs = _seqs(memory, "r")
    _assert_unique_increasing(seqs)
    resumed = next(e for e in memory.events if e.kind == "run_resumed")
    assert resumed.seq > emitted_before


def test_without_checkpoints_seq_stays_contiguous():
    memory = MemoryAuditSink()
    Orchestrator(TEMPLATE, audit=memory).run(COMPLEX)
    assert [e.seq for e in memory.events] == list(range(1, len(memory.events) + 1))
