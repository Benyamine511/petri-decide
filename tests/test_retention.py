"""Phase 4: optional automatic retention of the checkpoints of finished runs.

Before 0.4: you had to run ``purge`` yourself (cron); otherwise, the checkpoints of
finished runs (text and data included) piled up forever.
"""

from __future__ import annotations

import os
import time
from datetime import timedelta

import pytest

from helpers import TEMPLATE
from petri_decide import ConfigError, FileCheckpointStore, MemoryCheckpointStore, Orchestrator
from petri_decide.persistence.store import parse_duration
from test_cli import call

COMPLEX = "Compare les offres A et B et recommande la meilleure."


def _ok(task):
    task.charge(1)
    return "ok"


def _age(store, run_id, seconds):
    path = store.directory / f"{run_id}.json"
    old = time.time() - seconds
    os.utime(path, (old, old))


@pytest.mark.parametrize(
    ("value", "seconds"),
    [
        ("30d", 30 * 86400),
        ("12h", 43200),
        ("45m", 2700),
        ("3600s", 3600),
        ("90", 90),
        (5, 5.0),
        (timedelta(hours=1), 3600.0),
        ("0", 0.0),
    ],
)
def test_parse_duration(value, seconds):
    assert parse_duration(value) == seconds


@pytest.mark.parametrize("bad", ["-1d", "trente", "", True, None])
def test_parse_duration_errors(bad):
    with pytest.raises(ValueError, match="invalid duration"):
        parse_duration(bad)


def test_old_finished_checkpoints_are_purged_after_a_run(tmp_path):
    store = FileCheckpointStore(tmp_path)
    orch = Orchestrator(TEMPLATE, executors={"llm": _ok}, checkpoints=store, retention="1d")
    orch.run(COMPLEX, run_id="vieux")
    orch.run(COMPLEX, run_id="recent")
    store.save("interrompu", {"finished": False})
    _age(store, "vieux", 2 * 86400)
    _age(store, "interrompu", 3 * 86400)
    orch.close()  # 0.6.0: the purge runs in the background; close() waits for it
    orch._checkpointing._last_purge = float("-inf")  # lift the "once a minute" limit
    orch.run(COMPLEX, run_id="nouveau")
    orch.close()
    assert store.list_runs() == ["interrompu", "nouveau", "recent"]


def test_purge_happens_at_most_once_per_minute(tmp_path):
    store = FileCheckpointStore(tmp_path)
    orch = Orchestrator(TEMPLATE, executors={"llm": _ok}, checkpoints=store, retention="1h")
    orch.run(COMPLEX, run_id="a")
    orch.close()  # wait for the background purge started by this run
    _age(store, "a", 7200)
    orch.run(COMPLEX, run_id="b")  # less than a minute after the previous purge
    orch.close()
    assert "a" in store.list_runs()


def test_retention_zero_with_memory_store():
    store = MemoryCheckpointStore()
    orch = Orchestrator(TEMPLATE, executors={"llm": _ok}, checkpoints=store, retention=0)
    orch.run(COMPLEX, run_id="a")
    orch.close()
    assert store.list_runs() == []


def test_retention_errors_are_clear(tmp_path):
    with pytest.raises(ConfigError, match="retention requires a checkpoint store"):
        Orchestrator(TEMPLATE, executors={"llm": _ok}, retention="30d")
    with pytest.raises(ConfigError, match="retention: invalid duration"):
        Orchestrator(
            TEMPLATE,
            executors={"llm": _ok},
            checkpoints=MemoryCheckpointStore(),
            retention="bientôt",
        )


def test_purge_failure_never_fails_the_run(tmp_path):
    class Broken(MemoryCheckpointStore):
        def purge(self, *args, **kwargs):
            raise OSError("disque en lecture seule")

    orch = Orchestrator(TEMPLATE, executors={"llm": _ok}, checkpoints=Broken(), retention="1d")
    # close() (leaving ``orch``) waits for the background purge that warns.
    with pytest.warns(RuntimeWarning, match="retention: cannot purge the checkpoints"), orch:
        result = orch.run(COMPLEX)
    assert result.final_state == "deployed"


def test_cli_retention(tmp_path):
    code, _, err = call("run", TEMPLATE, "Résume ce texte.", "--retention", "30d")
    assert code == 2 and "--retention requires --checkpoints" in err
    code, _, _ = call(
        "run",
        TEMPLATE,
        "Résume ce texte.",
        "--checkpoints",
        tmp_path,
        "--retention",
        "0",
        "--allow-approve-all",
    )
    assert code == 0 and list(tmp_path.glob("*.json")) == []
