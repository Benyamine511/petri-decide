"""Checkpoints and resumption after a crash."""

import json

import pytest
from pydantic import BaseModel

from helpers import TEMPLATE, load_yaml
from petri_decide import CheckpointError, FileCheckpointStore, MemoryCheckpointStore, Orchestrator
from petri_decide.persistence import decode, encode, model_registry

COMPLEX = "Compare les offres A et B et recommande la meilleure."


class Model(BaseModel):
    x: int


class Crash(BaseException):
    """Simulates an abrupt stop (it is not an Exception: nothing catches it)."""


def ok_llm(task):
    task.charge(1)
    return "ok"


def crashing_llm(task):
    raise Crash()


def test_codec_roundtrip():
    # Since 0.4.0: the tuple is restored (was a list); the model is only restored
    # if it is in the registry; an unknown class is refused (was a dict).
    value = {"m": Model(x=1), "l": [1, (2, 3)], "s": "a"}
    models = model_registry([Model])
    assert decode(json.loads(json.dumps(encode(value))), models=models) == {
        "m": Model(x=1),
        "l": [1, (2, 3)],
        "s": "a",
    }
    with pytest.raises(CheckpointError, match="not serializable in a checkpoint"):
        encode(object())
    with pytest.raises(CheckpointError, match="not allowed"):
        decode({"__pydantic__": "module_absent:Classe", "data": {"x": 1}})


def test_file_store(tmp_path):
    store = FileCheckpointStore(tmp_path)
    store.save("run-1", {"a": 1})
    assert store.load("run-1") == {"a": 1}
    assert store.list_runs() == ["run-1"]
    assert not list(tmp_path.glob(".tmp-*"))
    store.delete("run-1")
    store.delete("run-1")
    assert store.load("run-1") is None
    with pytest.raises(CheckpointError, match="invalid run identifier"):
        store.save("../evil", {})
    (tmp_path / "broken.json").write_text("{")
    with pytest.raises(CheckpointError, match="unreadable"):
        store.load("broken")


def test_memory_store_copies_state():
    store = MemoryCheckpointStore()
    state = {"a": [1]}
    store.save("r", state)
    state["a"].append(2)
    assert store.load("r") == {"a": [1]} and store.list_runs() == ["r"]
    store.delete("r")
    assert store.load("r") is None


def test_crash_then_resume_gives_the_same_result(tmp_path):
    store = FileCheckpointStore(tmp_path)
    with pytest.raises(Crash):
        Orchestrator(TEMPLATE, executors={"llm": crashing_llm}, checkpoints=store).run(
            COMPLEX, run_id="run-1"
        )
    saved = store.load("run-1")
    assert saved["path"] == ["route_llm"] and not saved["finished"]

    restarted = Orchestrator(TEMPLATE, executors={"llm": ok_llm}, checkpoints=store)
    resumed = restarted.resume("run-1")
    reference = Orchestrator(TEMPLATE, executors={"llm": ok_llm}).run(COMPLEX)
    assert resumed.final_state == reference.final_state == "deployed"
    assert resumed.path == reference.path == ("route_llm", "run_llm", "approve")
    assert resumed.calls == 1
    assert restarted.resume("run-1").path == resumed.path  # finished run: nothing is replayed
    with pytest.raises(CheckpointError, match="already"):
        restarted.run(COMPLEX, run_id="run-1")


def test_resume_refuses_a_changed_configuration(tmp_path):
    store = FileCheckpointStore(tmp_path)
    with pytest.raises(Crash):
        Orchestrator(TEMPLATE, executors={"llm": crashing_llm}, checkpoints=store).run(
            COMPLEX, run_id="r2"
        )
    changed = load_yaml(TEMPLATE)
    changed["routing"]["tau"] = 0.55
    orch = Orchestrator(changed, executors={"llm": ok_llm}, checkpoints=store)
    with pytest.raises(CheckpointError, match="configuration changed"):
        orch.resume("r2")
    assert orch.resume("r2", force_config=True).final_state == "deployed"


def test_resume_errors(tmp_path):
    with pytest.raises(CheckpointError, match="no checkpoint store"):
        Orchestrator(TEMPLATE).resume("x")
    store = MemoryCheckpointStore()
    orch = Orchestrator(TEMPLATE, checkpoints=store)
    with pytest.raises(CheckpointError, match="unknown"):
        orch.resume("x")
    store.save("bad", {"format": "autre"})
    with pytest.raises(CheckpointError, match="format"):
        orch.resume("bad")
    store.save(
        "partial", {"format": "petri-decide/checkpoint@1", "config_hash": orch.config.fingerprint}
    )
    with pytest.raises(CheckpointError, match="incomplet"):
        orch.resume("partial", accept_unsigned=True)


def test_non_serializable_output_fails_early():
    orch = Orchestrator(
        TEMPLATE, executors={"llm": lambda t: object()}, checkpoints=MemoryCheckpointStore()
    )
    with pytest.raises(CheckpointError, match="serializable"):
        orch.run(COMPLEX)


def test_pydantic_output_survives_a_resume():
    store = MemoryCheckpointStore()
    orch = Orchestrator(
        TEMPLATE,
        executors={"llm": lambda t: Model(x=7)},
        checkpoints=store,
        keep_finished_data=True,  # erased by default since 0.6.0
    )
    run = orch.run(COMPLEX, run_id="model-run")
    assert orch.resume("model-run").output == Model(x=7) == run.output
