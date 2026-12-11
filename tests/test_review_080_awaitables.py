"""0.8.0.dev0 review R8-3 (Tests): B1 only looked at the top-level output.

An awaitable nested in an output (``{"c": coroutine}``, a list, a tuple, a set, an
``Outcome`` payload holding a dict...) ended ``done`` with a "coroutine was never awaited"
warning, and the awaitables that are not coroutines (``asyncio.Future``, async generator
objects) had no test. Now: the output is walked (cycles included), every coroutine found
is closed, and the run takes ``on_failure``.
"""

from __future__ import annotations

import asyncio
import functools
import gc
import warnings
from typing import Any

import pytest

import petri_decide as pd
from petri_decide.errors import ConfigError


def _cfg() -> dict[str, Any]:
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
    }


def _local(fn: Any) -> Any:
    fn.sends_to_llm = False
    return fn


async def _work() -> str:
    return "x"


async def _agen() -> Any:
    yield 1


def _shapes() -> list[tuple[str, Any]]:
    loop = asyncio.new_event_loop()
    future = loop.create_future()
    loop.close()
    return [
        ("dict", lambda: {"c": _work()}),
        ("list", lambda: [1, _work()]),
        ("tuple", lambda: ("a", (_work(),))),
        ("set", lambda: {_work()}),
        ("deep", lambda: {"a": [{"b": ({"c": _work()},)}]}),
        ("dict-key", lambda: {_work(): 1}),
        ("two", lambda: [_work(), _work()]),
        ("future", lambda: future),
        ("nested-future", lambda: {"f": future}),
        ("async-generator", _agen),
        ("nested-async-generator", lambda: [_agen()]),
        ("outcome-dict", lambda: pd.Outcome("s0_ok", {"c": _work()})),
    ]


SHAPES = _shapes()


@pytest.mark.parametrize(("name", "make"), SHAPES, ids=[name for name, _ in SHAPES])
def test_nested_awaitable_takes_on_failure_and_is_closed(name: str, make: Any):
    cfg = _cfg()
    if name.startswith("outcome"):
        cfg["net"]["transitions"]["s0"]["outcomes"] = {"s0_ok": "s0_ok"}
        cfg["net"]["transitions"]["s0_ok"] = {"pre": {"p0": 1}, "post": {"done": 1}}
        cfg["net"]["success"] = {"done": ["s0", "s0_ok"]}
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        with pd.Orchestrator(cfg, executors={"e0": _local(lambda task: make())}) as orchestrator:
            result = orchestrator.run("hello")
        gc.collect()
    assert result.final_state == "failed", (name, result.errors)
    assert result.path == ("f0",)
    assert any("awaitable" in error for error in result.errors), result.errors
    never_awaited = [w for w in caught if "never awaited" in str(w.message)]
    assert never_awaited == []


def test_a_cyclic_output_without_awaitable_is_still_kept():
    loop: list[Any] = [1]
    loop.append(loop)
    with pd.Orchestrator(_cfg(), executors={"e0": _local(lambda task: loop)}) as orchestrator:
        assert orchestrator.run("hello").final_state == "done"


def test_a_cyclic_output_holding_a_coroutine_is_refused():
    def make() -> Any:
        loop: list[Any] = [_work()]
        loop.append(loop)
        return loop

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        with pd.Orchestrator(_cfg(), executors={"e0": _local(lambda task: make())}) as orchestrator:
            result = orchestrator.run("hello")
        gc.collect()
    assert result.final_state == "failed"
    assert not [w for w in caught if "never awaited" in str(w.message)]


@pytest.mark.parametrize(
    "executor",
    [
        _agen,
        functools.partial(_agen),
    ],
    ids=["async-generator-function", "partial-async-generator-function"],
)
def test_async_generator_function_is_refused_at_construction(executor: Any):
    with pytest.raises(ConfigError, match=r"executors\.e0: .*async"):
        pd.Orchestrator(
            _cfg(),
            executors={"e0": _local(executor) if hasattr(executor, "__dict__") else executor},
        )
