"""Bugs found by the full-framework audit of the published 0.7.1 (fixed in 0.8.0.dev0).

B1: an ``async def`` executor, or an executor returning a coroutine, ended ``done`` with
the coroutine object as output (output_guard: block did not stop it).
B2: an output holding NaN or +-inf (even nested) raised a raw ValueError out of run()
instead of taking on_failure.
"""

from __future__ import annotations

import gc
import math
import warnings
from typing import Any

import pytest

import petri_decide as pd
from petri_decide.errors import ConfigError, RunError


def _cfg(**extra: Any) -> dict[str, Any]:
    return {
        "name": "one-step",
        "net": {
            "places": ["p0", "done", "failed"],
            "initial": {"p0": 1},
            "terminal": ["done", "failed"],
            "success": ["done"],
            "transitions": {
                "s0": {"pre": {"p0": 1}, "post": {"done": 1}, "executor": "e0", "on_failure": "f0"},
                "f0": {"pre": {"p0": 1}, "post": {"failed": 1}},
            },
        },
        "executors": {"e0": {"type": "echo"}},
        "humans": {"default": {"type": "approve_all", "trial_only": True}},
        **extra,
    }


def _local(fn: Any) -> Any:
    fn.sends_to_llm = False
    return fn


def _run(executor: Any, **extra: Any) -> pd.RunResult:
    with pd.Orchestrator(_cfg(**extra), executors={"e0": executor}) as orchestrator:
        return orchestrator.run("hello")


# -- B1: async executors -----------------------------------------------------------------


def test_async_def_executor_is_refused_at_construction():
    async def executor(task: Any) -> str:
        return "x"

    with pytest.raises(ConfigError, match=r"executors\.e0: .*async"):
        pd.Orchestrator(_cfg(), executors={"e0": _local(executor)})


def test_async_call_method_is_refused_at_construction():
    class Executor:
        sends_to_llm = False

        async def __call__(self, task: Any) -> str:
            return "x"

    with pytest.raises(ConfigError, match=r"executors\.e0: .*async"):
        pd.Orchestrator(_cfg(), executors={"e0": Executor()})


@pytest.mark.parametrize("guard", [False, True])
def test_coroutine_returned_by_a_sync_executor_takes_on_failure(guard: bool):
    async def work() -> str:
        return "x"

    extra = {"output_guard": {"policy": "block", "detectors": ["pii"]}} if guard else {}
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        result = _run(_local(lambda task: work()), **extra)
        gc.collect()
    assert result.final_state == "failed"
    assert result.path == ("f0",)
    assert result.output is None
    assert any("awaitable" in error for error in result.errors), result.errors
    # The coroutine was closed: no "coroutine ... was never awaited".
    assert not [w for w in caught if issubclass(w.category, RuntimeWarning)]


# -- B2: non-finite floats -----------------------------------------------------------------


@pytest.mark.parametrize(
    "value",
    [
        math.nan,
        math.inf,
        -math.inf,
        {"score": math.nan},
        [1.0, math.inf],
        {"a": ({"b": [-math.inf]},)},
    ],
    ids=["nan", "inf", "-inf", "nested-nan", "list-inf", "deep"],
)
def test_non_finite_output_takes_on_failure(value: Any):
    result = _run(_local(lambda task: value))
    assert result.final_state == "failed"
    assert result.path == ("f0",)
    assert any("non-finite" in error for error in result.errors), result.errors


def test_non_finite_output_without_on_failure_stops_cleanly():
    cfg = _cfg()
    del cfg["net"]["transitions"]["s0"]["on_failure"]
    del cfg["net"]["transitions"]["f0"]
    # The documented stop of a failure without on_failure (RunError naming the error
    # type), no longer the raw ValueError of the JSON encoder.
    with pd.Orchestrator(cfg, executors={"e0": _local(lambda task: math.nan)}) as orchestrator:
        with pytest.raises(RunError, match=r"s0: failure without on_failure \(ExecutionError\)"):
            orchestrator.run("hello")


def test_finite_floats_and_cycles_are_kept():
    loop: list[Any] = [1.5]
    loop.append(loop)
    assert _run(_local(lambda task: {"score": 0.25, "n": [1, 2.0]})).final_state == "done"
    # A cyclic output is not a non-finite float (it is reported unhashable, as before).
    assert _run(_local(lambda task: loop)).final_state == "done"
