"""File run coordinator across real processes on this machine (multiprocessing, spawn).

Roadmap point 5 (ADR 0003): processes racing on one run, a crashed holder, a fenced-off
holder, tokens across processes, and two orchestrators in two processes. Deterministic:
processes synchronize on events and barriers, and the takeover after the TTL is
simulated with a clock shifted past it, never by sleeping. Synthetic data only.
"""

from __future__ import annotations

import multiprocessing
import os
import time
from pathlib import Path

import pytest

from petri_decide import (
    FencedOffError,
    FileCheckpointStore,
    FileRunCoordinator,
    Orchestrator,
    RunLockedError,
)

TTL = 60.0
TIMEOUT = 60
KEY = "synthetic-test-only-process-key-9b1d3f5a7c9e1b3d5f7a9c1e3b5d7f9a"
CONTEXT = multiprocessing.get_context("spawn")


def _after_the_ttl() -> float:
    return time.time() + TTL + 1


def _race(directory: str, barrier, results) -> None:
    coordinator = FileRunCoordinator(directory)
    barrier.wait(TIMEOUT)
    try:
        results.put(coordinator.acquire("run-1", TTL).token)
    except RunLockedError:
        results.put("locked")


def _hold_and_die(directory: str, results) -> None:
    results.put(FileRunCoordinator(directory).acquire("run-1", TTL))
    results.close()
    results.join_thread()  # the lease reached the parent; then the process is killed
    os._exit(0)  # killed while holding the lease: no release, no cleanup


def _write_late(directory: str, lease, results) -> None:
    try:
        with FileRunCoordinator(directory).fenced(lease, generation=3):
            results.put("written")
    except FencedOffError as exc:
        results.put(type(exc).__name__)


def _acquire_release(directory: str, results) -> None:
    coordinator = FileRunCoordinator(directory)
    lease = coordinator.acquire("run-1", TTL)
    coordinator.release(lease)
    results.put(lease.token)


def _config():
    return {
        "net": {
            "places": ["start", "done"],
            "initial": {"start": 1},
            "terminal": ["done"],
            "transitions": {"work": {"pre": {"start": 1}, "post": {"done": 1}, "executor": "e"}},
        }
    }


def _orchestrator(root: str, effect) -> Orchestrator:
    return Orchestrator(
        _config(),
        executors={"e": effect},
        checkpoints=FileCheckpointStore(Path(root) / "checkpoints"),
        coordinator=FileRunCoordinator(Path(root) / "leases"),
        lease_ttl=TTL,
        audit_key=KEY,
        audit_key_env=None,
    )


class _Effect:
    def __init__(self, root: str, name: str, refused) -> None:
        self.root, self.name, self.refused = root, name, refused

    def __call__(self, task) -> str:
        with (Path(self.root) / "effects.txt").open("a", encoding="utf-8") as stream:
            stream.write(self.name + "\n")
        if not self.refused.wait(TIMEOUT):
            raise RuntimeError("the other process was never refused")
        return self.name


def _resume(root: str, name: str, barrier, refused, results) -> None:
    with _orchestrator(root, _Effect(root, name, refused)) as orch:
        barrier.wait(TIMEOUT)
        try:
            results.put(orch.resume("run-1").final_state)
        except RunLockedError:
            refused.set()
            results.put("locked")


def _start(target, *args):
    process = CONTEXT.Process(target=target, args=args)
    process.start()
    return process


def _collect(results, processes, count):
    found = [results.get(timeout=TIMEOUT) for _ in range(count)]
    for process in processes:
        process.join(TIMEOUT)
        assert process.exitcode == 0
    return found


def test_processes_racing_on_one_run_exactly_one_acquires(tmp_path):
    barrier, results = CONTEXT.Barrier(4), CONTEXT.Queue()
    processes = [_start(_race, str(tmp_path), barrier, results) for _ in range(4)]
    found = _collect(results, processes, 4)
    assert sorted(found, key=str) == [1, "locked", "locked", "locked"]


def test_a_killed_holder_is_taken_over_after_the_ttl(tmp_path):
    results = CONTEXT.Queue()
    crashed = _collect(results, [_start(_hold_and_die, str(tmp_path), results)], 1)[0]
    with pytest.raises(RunLockedError, match="already running"):
        FileRunCoordinator(tmp_path).acquire("run-1", TTL)
    later = FileRunCoordinator(tmp_path, clock=_after_the_ttl)
    assert later.acquire("run-1", TTL).token == crashed.token + 1


def test_a_holder_in_another_process_is_fenced_off_after_a_takeover(tmp_path):
    results = CONTEXT.Queue()
    old = _collect(results, [_start(_hold_and_die, str(tmp_path), results)], 1)[0]
    newer = FileRunCoordinator(tmp_path, clock=_after_the_ttl)
    lease = newer.acquire("run-1", TTL)
    with newer.fenced(lease, generation=2):
        pass
    found = _collect(results, [_start(_write_late, str(tmp_path), old, results)], 1)
    assert found == ["FencedOffError"]


def test_tokens_increase_across_processes(tmp_path):
    results = CONTEXT.Queue()
    tokens = []
    for _ in range(3):
        tokens += _collect(results, [_start(_acquire_release, str(tmp_path), results)], 1)
    assert tokens == [1, 2, 3]


def test_two_orchestrators_in_two_processes_exactly_one_advances(tmp_path):
    def crash(task):
        raise SystemExit("synthetic crash")

    with (
        _orchestrator(str(tmp_path), crash) as setup,
        pytest.raises(SystemExit, match="synthetic crash"),
    ):
        setup.run("synthetic request", run_id="run-1")  # leaves a run to resume
    barrier, refused, results = CONTEXT.Barrier(2), CONTEXT.Event(), CONTEXT.Queue()
    processes = [
        _start(_resume, str(tmp_path), name, barrier, refused, results) for name in ("p1", "p2")
    ]
    found = _collect(results, processes, 2)
    assert sorted(found) == ["done", "locked"]
    effects = (tmp_path / "effects.txt").read_text(encoding="utf-8").split()
    assert len(effects) == 1
