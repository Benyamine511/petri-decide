"""Phase 3, point 14 a : rétention des checkpoints (purge).

Avant 0.3.1, les checkpoints des runs terminés (texte, données et sorties en clair)
restaient indéfiniment, sans outil pour les supprimer.
"""

from __future__ import annotations

import os
import time

import pytest

from helpers import TEMPLATE
from petri_decide import FileCheckpointStore, MemoryCheckpointStore, Orchestrator
from test_cli import call

SIMPLE = "Résume ce paragraphe."


class Crash(BaseException):
    pass


def _crash(task):
    raise Crash()


def _ok(task):
    task.charge(1)
    return "ok"


def _fill(store):
    orch = Orchestrator(TEMPLATE, checkpoints=store)
    orch.run(SIMPLE, run_id="fini-1")
    orch.run(SIMPLE, run_id="fini-2")
    with pytest.raises(Crash):
        Orchestrator(TEMPLATE, executors={"llm": _crash}, checkpoints=store).run(
            "Compare A et B et recommande la meilleure.", run_id="en-panne"
        )


def _age(store, run_id, seconds):
    path = store.directory / f"{run_id}.json"
    old = time.time() - seconds
    os.utime(path, (old, old))


def test_file_store_purges_old_finished_runs_only(tmp_path):
    store = FileCheckpointStore(tmp_path)
    _fill(store)
    for run_id in ("fini-1", "en-panne"):
        _age(store, run_id, 3 * 86400)
    assert store.purge(86400) == ["fini-1"]  # fini-2 trop récent, en-panne non terminé
    assert store.list_runs() == ["en-panne", "fini-2"]
    assert store.purge(0) == ["fini-2"]
    # le run interrompu reste reprenable
    assert Orchestrator(TEMPLATE, executors={"llm": _ok}, checkpoints=store).resume("en-panne").ok
    assert store.purge(0, finished_only=False) == ["en-panne"]
    assert store.list_runs() == []


def test_purge_never_touches_a_running_run(tmp_path):
    store = FileCheckpointStore(tmp_path)
    store.save("actif", {"finished": True})
    store.claim("actif")
    try:
        assert store.purge(0, finished_only=False) == []
    finally:
        store.release("actif")
    assert store.purge(0) == ["actif"]


def test_memory_store_purge():
    now = [1000.0]
    store = MemoryCheckpointStore(clock=lambda: now[0])
    store.save("vieux", {"finished": True})
    store.save("encours", {"finished": False})
    now[0] += 100
    store.save("recent", {"finished": True})
    assert store.purge(50) == ["vieux"]
    assert store.list_runs() == ["encours", "recent"]


def test_cli_purge(tmp_path):
    store = FileCheckpointStore(tmp_path / "ck")
    _fill(store)
    _age(store, "fini-1", 40 * 86400)
    code, out, _ = call("purge", tmp_path / "ck", "--older-than", "30d")
    assert code == 0 and "1 checkpoint(s) supprimé(s)" in out and "fini-1" in out
    assert call("purge", tmp_path / "ck", "--older-than", "trente")[0] == 2
    assert call("purge", tmp_path / "absent", "--older-than", "1d")[0] == 2
    code, out, _ = call("purge", tmp_path / "ck", "--older-than", "0", "--all")
    assert code == 0 and store.list_runs() == []
