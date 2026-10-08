"""Fan-out : exécution réellement parallèle des exécutants indépendants."""

import threading
import time

import pytest

from helpers import fan_config
from petri_decide import Orchestrator, RunError


def test_independent_executors_run_concurrently():
    barrier = threading.Barrier(2, timeout=5)  # bloquerait si l'exécution était séquentielle

    def worker(name):
        def run(task):
            barrier.wait()
            return name

        return run

    result = Orchestrator(fan_config(), executors={"ea": worker("A"), "eb": worker("B")}).run("x")
    assert result.final_state == "done"
    assert result.path == ("split", "run_a", "run_b", "join")
    assert dict(result.data) == {"a": "A", "b": "B"}
    assert result.output == "B"  # dernière sortie dans l'ordre du lot : déterministe


def test_parallelism_can_be_disabled():
    active, peak, lock = [0], [0], threading.Lock()

    def worker(task):
        with lock:
            active[0] += 1
            peak[0] = max(peak[0], active[0])
        time.sleep(0.05)
        with lock:
            active[0] -= 1
        return task.transition

    result = Orchestrator(fan_config(parallel=False), executors={"ea": worker, "eb": worker}).run(
        "x"
    )
    assert peak[0] == 1
    assert result.path == ("split", "run_a", "run_b", "join")


def test_failure_without_on_failure_in_a_batch_stops_the_run():
    def boom(task):
        raise ValueError("panne")

    with pytest.raises(RunError, match="run_b"):
        Orchestrator(fan_config(), executors={"ea": lambda t: 1, "eb": boom}).run("x")
