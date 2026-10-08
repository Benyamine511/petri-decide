"""I4 : un même ``run_id`` ne s'exécute qu'une fois à la fois, sans verrou orphelin.

Avant 0.3.1, ``run`` vérifiait l'absence de checkpoint puis démarrait (TOCTOU) : avec
``FileCheckpointStore``, 5 lancements simultanés sur 8 exécutaient l'exécutant pour le
même run. Désormais le run est réservé avant tout traitement (``RunLockedError``).
"""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
import threading
import time

import pytest

import petri_decide
from helpers import ROOT, TEMPLATE
from petri_decide import (
    CheckpointError,
    FileCheckpointStore,
    MemoryCheckpointStore,
    Orchestrator,
)

SIMPLE = "Résume ce paragraphe."


def _locked():
    return petri_decide.RunLockedError


class SlowSave(MemoryCheckpointStore):
    """Stockage distant simulé (latence de 10 ms par sauvegarde)."""

    def save(self, run_id, state):
        time.sleep(0.01)
        super().save(run_id, state)


class PlainStore:
    """Stockage maison sans ``claim`` / ``release`` (repli : exclusivité dans le processus)."""

    def __init__(self):
        self._inner = SlowSave()

    def save(self, run_id, state):
        self._inner.save(run_id, state)

    def load(self, run_id):
        return self._inner.load(run_id)

    def delete(self, run_id):
        self._inner.delete(run_id)

    def list_runs(self):
        return self._inner.list_runs()


def _stores(tmp_path):
    return {
        "fichier": FileCheckpointStore(tmp_path / "ck"),
        "mémoire-lente": SlowSave(),
        "maison-sans-claim": PlainStore(),
    }


@pytest.mark.parametrize("kind", ["fichier", "mémoire-lente", "maison-sans-claim"])
def test_concurrent_duplicates_execute_once(tmp_path, kind):
    """Scénarios r07 (O) et r08 : 8 lancements simultanés du même run_id."""
    store = _stores(tmp_path)[kind]
    ran = []

    def agent(task):
        ran.append(task.run_id)
        time.sleep(0.05)
        return "x"

    orch = Orchestrator(TEMPLATE, executors={"agent": agent}, checkpoints=store)
    results = orch.run_many(
        [{"text": SIMPLE, "run_id": "dossier-42"}] * 8, concurrency=8, return_exceptions=True
    )
    assert len(ran) == 1
    done = [r for r in results if isinstance(r, petri_decide.Result)]
    refused = [r for r in results if isinstance(r, Exception)]
    assert len(done) == 1 and len(refused) == 7
    # Refus propres : déjà en cours, ou déjà enregistré (lancement arrivé après la fin).
    assert all(isinstance(r, CheckpointError) for r in refused)
    assert any(isinstance(r, _locked()) for r in refused)
    assert all("resume" in str(r) for r in refused)


def _blocking_agent():
    started, release, ran = threading.Event(), threading.Event(), []

    def agent(task):
        ran.append(task.run_id)
        started.set()
        release.wait(5)
        return "x"

    return agent, started, release, ran


@pytest.mark.parametrize("with_store", [False, True])
def test_second_launch_fails_cleanly_without_calling_the_executor(tmp_path, with_store):
    agent, started, release, ran = _blocking_agent()
    store = FileCheckpointStore(tmp_path / "ck") if with_store else None
    orch = Orchestrator(TEMPLATE, executors={"agent": agent}, checkpoints=store)
    worker = threading.Thread(target=orch.run, args=(SIMPLE,), kwargs={"run_id": "r"})
    worker.start()
    assert started.wait(5)
    try:
        with pytest.raises(_locked(), match="déjà en cours"):
            orch.run(SIMPLE, run_id="r")
        if with_store:
            with pytest.raises(_locked()):
                orch.resume("r")
    finally:
        release.set()
        worker.join(5)
    assert ran == ["r"]
    # Le verrou est rendu à la fin : un nouveau run_id passe, et le même est « enregistré ».
    if with_store:
        with pytest.raises(CheckpointError, match="déjà enregistré"):
            orch.run(SIMPLE, run_id="r")
        assert not (tmp_path / "ck" / "r.lock").exists()


def test_lock_is_released_when_the_run_fails(tmp_path):
    store = FileCheckpointStore(tmp_path / "ck")

    def broken(task):
        raise KeyboardInterrupt  # arrêt brutal au milieu du run

    with pytest.raises(KeyboardInterrupt):
        Orchestrator(TEMPLATE, executors={"agent": broken}, checkpoints=store).run(
            SIMPLE, run_id="r"
        )
    result = Orchestrator(TEMPLATE, checkpoints=store).resume("r")
    assert result.final_state is not None


_HOLDER = textwrap.dedent(
    """
    import sys, time
    sys.path.insert(0, {src!r})
    from petri_decide import FileCheckpointStore
    store = FileCheckpointStore({directory!r})
    store.claim("r")
    print("pris", flush=True)
    time.sleep(60)
    """
)


def _start_holder(directory):
    code = _HOLDER.format(src=str(ROOT / "src"), directory=str(directory))
    proc = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
    assert proc.stdout is not None and proc.stdout.readline().strip() == "pris"
    return proc


def test_another_process_holds_the_run_then_crashes(tmp_path):
    """Exclusivité entre processus, puis verrou orphelin après un arrêt brutal (SIGKILL)."""
    directory = tmp_path / "ck"
    store = FileCheckpointStore(directory)
    ran = []
    orch = Orchestrator(
        TEMPLATE, executors={"agent": lambda t: ran.append(1) or "x"}, checkpoints=store
    )
    holder = _start_holder(directory)
    try:
        with pytest.raises(_locked()) as info:
            orch.run(SIMPLE, run_id="r")
        assert f"processus {holder.pid}" in str(info.value)
        assert ran == []
    finally:
        holder.kill()  # SIGKILL sous POSIX, TerminateProcess sous Windows
        holder.wait(5)
    assert (directory / "r.lock").exists()  # fichier orphelin laissé par le crash
    assert orch.run(SIMPLE, run_id="r").final_state is not None
    assert ran == [1]


def test_resume_after_a_hard_crash_of_another_process(tmp_path):
    """Un processus meurt en plein run (os._exit) : la reprise fonctionne ailleurs."""
    directory = tmp_path / "ck"
    code = textwrap.dedent(
        f"""
        import os, sys
        sys.path.insert(0, {str(ROOT / "src")!r})
        from petri_decide import FileCheckpointStore, Orchestrator
        def dies(task):
            os._exit(9)
        Orchestrator({str(TEMPLATE)!r}, executors={{"agent": dies}},
                     checkpoints=FileCheckpointStore({str(directory)!r})).run(
            {SIMPLE!r}, run_id="r")
        """
    )
    assert subprocess.run([sys.executable, "-c", code], check=False).returncode == 9
    assert (directory / "r.lock").exists() and (directory / "r.json").exists()
    store = FileCheckpointStore(directory)
    assert store.list_runs() == ["r"]  # le .lock n'est pas un run
    result = Orchestrator(TEMPLATE, checkpoints=store).resume("r")
    assert result.final_state is not None


def test_memory_store_claims():
    store = MemoryCheckpointStore()
    store.claim("r")
    with pytest.raises(_locked()):
        store.claim("r")
    store.release("r")
    store.claim("r")
    store.release("r")
    store.release("absent")  # sans erreur


def test_file_store_claims_in_one_process(tmp_path):
    store = FileCheckpointStore(tmp_path)
    other = FileCheckpointStore(tmp_path)  # autre instance, même dossier
    store.claim("r")
    for contender in (store, other):
        with pytest.raises(_locked()):
            contender.claim("r")
    store.release("r")
    other.claim("r")
    other.release("r")
    store.release("r")  # non détenu : sans erreur
    assert not (tmp_path / "r.lock").exists()
    assert os.listdir(tmp_path) == []
