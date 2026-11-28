"""I4: the same ``run_id`` only runs once at a time, without an orphan lock.

In 0.3.0, ``run`` checked that there was no checkpoint then started (TOCTOU): with
``FileCheckpointStore``, 5 simultaneous starts out of 8 ran the executor for the same run.
Now the run is reserved before any processing (``RunLockedError``).
"""

from __future__ import annotations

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
    """Simulated remote storage (10 ms latency per save)."""

    def save(self, run_id, state):
        time.sleep(0.01)
        super().save(run_id, state)


class PlainStore:
    """Custom storage without ``claim`` / ``release`` (fallback: exclusivity within the process)."""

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
        "file": FileCheckpointStore(tmp_path / "ck"),
        "slow-memory": SlowSave(),
        "custom-without-claim": PlainStore(),
    }


@pytest.mark.parametrize("kind", ["file", "slow-memory", "custom-without-claim"])
def test_concurrent_duplicates_execute_once(tmp_path, kind):
    """Scenarios r07 (O) and r08: 8 simultaneous starts of the same run_id."""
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
    # Clean refusals: already running, or already recorded (start arrived after the end).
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
        with pytest.raises(_locked(), match="already running"):
            orch.run(SIMPLE, run_id="r")
        if with_store:
            with pytest.raises(_locked(), match="already running"):
                orch.resume("r")
    finally:
        release.set()
        worker.join(5)
    assert ran == ["r"]
    # The lock is released at the end: a new run_id goes through, and the same one is "recorded".
    if with_store:
        with pytest.raises(CheckpointError, match="already saved"):
            orch.run(SIMPLE, run_id="r")
        assert not (tmp_path / "ck" / "r.lock").exists()


def test_lock_is_released_when_the_run_fails(tmp_path):
    store = FileCheckpointStore(tmp_path / "ck")

    def broken(task):
        raise KeyboardInterrupt  # abrupt stop in the middle of the run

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
    """Exclusivity between processes, then orphan lock after an abrupt stop (SIGKILL)."""
    directory = tmp_path / "ck"
    store = FileCheckpointStore(directory)
    ran = []
    orch = Orchestrator(
        TEMPLATE, executors={"agent": lambda t: ran.append(1) or "x"}, checkpoints=store
    )
    holder = _start_holder(directory)
    try:
        with pytest.raises(_locked(), match="already running") as info:
            orch.run(SIMPLE, run_id="r")
        assert f"process {holder.pid}" in str(info.value)
        assert ran == []
    finally:
        holder.kill()  # SIGKILL sous POSIX, TerminateProcess sous Windows
        holder.wait(5)
        holder.stdout.close()  # T-RW: the pipe is closed, not left to the GC
    assert (directory / "r.lock").exists()  # orphan file left by the crash
    assert orch.run(SIMPLE, run_id="r").final_state is not None
    assert ran == [1]


def test_resume_after_a_hard_crash_of_another_process(tmp_path):
    """A process dies in the middle of a run (os._exit): resumption works elsewhere."""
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
    assert store.list_runs() == ["r"]  # the .lock is not a run
    result = Orchestrator(TEMPLATE, checkpoints=store).resume("r")
    assert result.final_state is not None


def test_memory_store_claims():
    store = MemoryCheckpointStore()
    store.claim("r")
    with pytest.raises(_locked(), match="already running"):
        store.claim("r")
    store.release("r")
    store.claim("r")
    store.release("r")
    store.release("absent")  # without error


def test_file_store_claims_in_one_process(tmp_path):
    store = FileCheckpointStore(tmp_path)
    other = FileCheckpointStore(tmp_path)  # other instance, same folder
    store.claim("r")
    for contender in (store, other):
        with pytest.raises(_locked(), match="already running"):
            contender.claim("r")
    store.release("r")
    other.claim("r")
    other.release("r")
    store.release("r")  # not held: without error
    assert not (tmp_path / "r.lock").exists()
    assert list(tmp_path.iterdir()) == []
