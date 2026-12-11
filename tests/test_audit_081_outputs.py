"""0.8.1, external audit of 0.8.0, points 2 and 5: the twin holes of B1 and B2.

* B2 (non-finite floats): a ``NaN`` or an infinity used as a **dict key**
  (``{float("nan"): 1}``) was turned into the text ``"NaN"`` by the fingerprint before the
  non-finite check: the run ended ``done`` without checkpoint, and with a
  ``MemoryCheckpointStore`` a raw ``ValueError`` of the JSON encoder escaped ``run()``.
* B1 (awaitables): a coroutine inside a **dataclass** of the output was not seen: the run
  ended ``done`` even with ``output_guard: block``, the coroutine never awaited.
* Depth: an output nested deeper than the fingerprint limit (200 levels) escaped ``run()``
  as a raw ``TypeError`` (with a checkpoint store) or ``RecursionError`` (2000 levels). It
  now takes ``on_failure`` like any other invalid output; a ``data`` that deep is refused
  by ``run()`` with a clear ``TypeError`` instead of a ``RecursionError``.
"""

from __future__ import annotations

import dataclasses
import gc
import warnings
from typing import Any

import pytest

import petri_decide as pd
from petri_decide.audit import stable_hash


def _cfg(guard: bool = False) -> dict[str, Any]:
    cfg: dict[str, Any] = {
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
    if guard:
        cfg["output_guard"] = {"policy": "block", "detectors": ["pii"]}
    return cfg


async def _work() -> str:
    return "x"


@dataclasses.dataclass
class Box:
    value: Any


@dataclasses.dataclass(frozen=True)
class Pair:
    left: Any
    right: Any = None


def _nest(levels: int) -> Any:
    value: Any = "leaf"
    for _ in range(levels):
        value = [value]
    return value


def _run(make: Any, *, guard: bool = False, checkpoints: bool = False, data: Any = None):
    def executor(task: Any) -> Any:
        return make()

    executor.sends_to_llm = False  # type: ignore[attr-defined]
    options: dict[str, Any] = {"checkpoints": pd.MemoryCheckpointStore()} if checkpoints else {}
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        with pd.Orchestrator(_cfg(guard), executors={"e0": executor}, **options) as orch:
            result = orch.run("hello", data=data)
        gc.collect()
    never_awaited = [w for w in caught if "never awaited" in str(w.message)]
    return result, never_awaited


STORES = pytest.mark.parametrize("checkpoints", [False, True], ids=["no-store", "memory-store"])

# -- B2: non-finite dict keys ------------------------------------------------------------------

NON_FINITE_KEYS = [
    ("nan-key", lambda: {float("nan"): 1}),
    ("inf-key", lambda: {float("inf"): 1}),
    ("minus-inf-key", lambda: {float("-inf"): "x"}),
    ("nested-nan-key", lambda: {"a": [{float("nan"): 1}]}),
    ("tuple-key", lambda: {(1, float("nan")): 1}),
    ("frozenset-key", lambda: {frozenset({float("inf")}): 1}),
    ("dataclass-field", lambda: Box({float("nan"): 1})),
]


@STORES
@pytest.mark.parametrize(("name", "make"), NON_FINITE_KEYS, ids=[n for n, _ in NON_FINITE_KEYS])
def test_a_non_finite_key_takes_on_failure(name, make, checkpoints):
    result, _ = _run(make, checkpoints=checkpoints)
    assert result.final_state == "failed", (name, result.errors)
    assert result.path == ("f0",)
    assert any("non-finite" in error for error in result.errors), result.errors


def test_a_non_finite_key_has_no_fingerprint():
    for key in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValueError, match="non-finite"):
            stable_hash({key: 1})
    assert stable_hash({1.5: 1}) == stable_hash({"1.5": 1})  # finite float keys unchanged


# -- B1: awaitables inside dataclasses -------------------------------------------------------

AWAITABLE_SHAPES = [
    ("dataclass", lambda: Box(_work())),
    ("frozen-dataclass", lambda: Pair("a", _work())),
    ("dataclass-in-list", lambda: [1, Box({"c": _work()})]),
    ("dict-of-dataclass", lambda: {"k": Pair(Box(_work()))}),
]


@STORES
@pytest.mark.parametrize("guard", [False, True], ids=["no-guard", "guard-block"])
@pytest.mark.parametrize(("name", "make"), AWAITABLE_SHAPES, ids=[n for n, _ in AWAITABLE_SHAPES])
def test_an_awaitable_in_a_dataclass_takes_on_failure_and_is_closed(name, make, guard, checkpoints):
    result, never_awaited = _run(make, guard=guard, checkpoints=checkpoints)
    assert result.final_state == "failed", (name, result.errors)
    assert result.path == ("f0",)
    assert any("awaitable" in error for error in result.errors), result.errors
    assert never_awaited == []


def test_an_awaitable_in_a_pydantic_model_takes_on_failure():
    pydantic = pytest.importorskip("pydantic")

    class Holder(pydantic.BaseModel):
        model_config = pydantic.ConfigDict(arbitrary_types_allowed=True)
        value: Any

    result, never_awaited = _run(lambda: Holder(value=[_work()]))
    assert result.final_state == "failed", result.errors
    assert never_awaited == []


# -- depth ------------------------------------------------------------------------------------


@STORES
@pytest.mark.parametrize("guard", [False, True], ids=["no-guard", "guard-block"])
@pytest.mark.parametrize("levels", [330, 2000, 20000])
def test_a_too_deep_output_takes_on_failure_never_a_raw_error(levels, guard, checkpoints):
    result, _ = _run(lambda: _nest(levels), guard=guard, checkpoints=checkpoints)
    assert result.final_state == "failed", result.errors
    assert result.path == ("f0",)
    if not guard:
        assert any("nested deeper than" in error for error in result.errors), result.errors


@STORES
def test_a_deep_but_bounded_output_is_still_kept(checkpoints):
    result, _ = _run(lambda: _nest(150), checkpoints=checkpoints)
    assert result.final_state == "done", result.errors


def test_a_too_deep_dataclass_chain_takes_on_failure():
    def chain() -> Any:
        value: Any = "leaf"
        for _ in range(400):
            value = Box(value)
        return value

    result, _ = _run(chain)
    assert result.final_state == "failed", result.errors


def test_a_cyclic_output_is_still_kept():
    loop: list[Any] = [1]
    loop.append(loop)
    result, _ = _run(lambda: loop)
    assert result.final_state == "done"


@STORES
@pytest.mark.parametrize("levels", [330, 2000])
def test_too_deep_data_is_a_clear_type_error(levels, checkpoints):
    with pytest.raises(TypeError, match="nested deeper than"):
        _run(lambda: "ok", checkpoints=checkpoints, data={"d": _nest(levels)})


@STORES
def test_deep_but_bounded_data_still_runs(checkpoints):
    result, _ = _run(lambda: "ok", checkpoints=checkpoints, data={"d": _nest(150)})
    assert result.final_state == "done", result.errors
