"""Phase 3, items 2 and 3: reversible checkpoint codec without code import.

In 0.3.0: ``{1: "a"}`` came back as ``{"1": "a"}``, a tuple came back as a list, a set was
refused; and a checkpoint could make any module be imported
(``{"__pydantic__": "module:Class"}``, scenario r07 J).
"""

from __future__ import annotations

import json
import sys

import pytest
from pydantic import BaseModel

from helpers import TEMPLATE
from petri_decide import CheckpointError, FileCheckpointStore, Orchestrator
from petri_decide import persistence as codec

COMPLEX = "Compare les offres A et B et recommande la meilleure."


class Reco(BaseModel):
    reco: str


class Crash(BaseException):
    pass


def _roundtrip(value):
    return codec.decode(json.loads(json.dumps(codec.encode(value))))


@pytest.mark.parametrize(
    "value",
    [
        {1: "a", "t": (1, 2)},
        {(1, 2): "clé tuple", None: 0, 2.5: True},
        {"ensemble": {3, 1, 2}, "figé": frozenset({"x", "y"})},
        [(1, [2, (3,)]), {"a": ()}],
        {"__petri__": "donnée utilisateur", "__pydantic__": 1},
        {"x": {"__pydantic__": "a:b", "data": 1}},
        {"texte": "é", "n": None, "f": 1.5, "liste": [1, "2"]},
    ],
)
def test_encoding_is_reversible(value):
    assert _roundtrip(value) == value
    restored = _roundtrip(value)
    assert type(restored) is type(value)


def test_tuple_and_set_types_are_restored():
    restored = _roundtrip({"t": (1, 2), "s": {1}, "f": frozenset({1})})
    assert type(restored["t"]) is tuple and type(restored["s"]) is set
    assert type(restored["f"]) is frozenset


def test_plain_json_stays_readable():
    value = {"a": [1, {"b": "c"}], "n": None}
    assert codec.encode(value) == value


def test_models_need_the_registry():
    encoded = json.loads(json.dumps(codec.encode({"m": Reco(reco="A")})))
    with pytest.raises(CheckpointError, match="not allowed"):
        codec.decode(encoded)
    assert codec.decode(encoded, models=codec.model_registry([Reco])) == {"m": Reco(reco="A")}


def test_legacy_checkpoint_values_are_still_read():
    legacy = {"m": {"__pydantic__": f"{__name__}:Reco", "data": {"reco": "A"}}, "l": [1, 2]}
    assert codec.decode(legacy, models=codec.model_registry([Reco])) == {
        "m": Reco(reco="A"),
        "l": [1, 2],
    }


@pytest.mark.parametrize("tag", ["legacy", "new"])
def test_checkpoint_never_imports_a_module(tmp_path, monkeypatch, tag):
    marker = tmp_path / "importé"
    (tmp_path / "petri_evil_mod.py").write_text(
        f"open({str(marker)!r}, 'w').write('oui')\nclass X:\n    pass\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    value = (
        {"__pydantic__": "petri_evil_mod:X", "data": {}}
        if tag == "legacy"
        else {"__petri__": "model", "class": "petri_evil_mod:X", "data": {}}
    )
    with pytest.raises(CheckpointError, match="checkpoint_models"):
        codec.decode(value)
    assert not marker.exists() and "petri_evil_mod" not in sys.modules


def _crash(task):
    raise Crash()


def _ok(task):
    task.charge(1)
    return "ok"


def _crashed_run(store, data):
    with pytest.raises(Crash):
        Orchestrator(TEMPLATE, executors={"llm": _crash}, checkpoints=store).run(
            COMPLEX, run_id="r1", data=data
        )


def test_resume_restores_types_and_allowed_models(tmp_path):
    store = FileCheckpointStore(tmp_path)
    data = {"m": Reco(reco="A"), "t": (1, 2), "k": {1: "a"}, "s": {"x"}}
    _crashed_run(store, data)

    plain = Orchestrator(TEMPLATE, executors={"llm": _ok}, checkpoints=store)
    with pytest.raises(CheckpointError, match="Reco"):
        plain.resume("r1")

    allowed = Orchestrator(
        TEMPLATE, executors={"llm": _ok}, checkpoints=store, checkpoint_models=[Reco]
    )
    result = allowed.resume("r1")
    assert result.final_state == "deployed" and result.data == data


def test_executor_output_model_is_allowed_automatically(tmp_path):
    class Declared:
        output_model = Reco

        def __call__(self, task):
            task.charge(1)
            return "ok"

    store = FileCheckpointStore(tmp_path)
    _crashed_run(store, {"m": Reco(reco="B")})
    result = Orchestrator(TEMPLATE, executors={"llm": Declared()}, checkpoints=store).resume("r1")
    assert result.data["m"] == Reco(reco="B")


def test_resume_reads_a_0_3_0_checkpoint(tmp_path):
    store = FileCheckpointStore(tmp_path)
    _crashed_run(store, {"m": Reco(reco="C"), "l": [1]})
    saved = store.load("r1")
    saved["data"] = {"m": {"__pydantic__": f"{__name__}:Reco", "data": {"reco": "C"}}, "l": [1]}
    for signed in ("mac", "text_hash"):  # unsigned format before 0.5.1
        saved.pop(signed)
    saved["format"] = "petri-decide/checkpoint@1"
    store.save("r1", saved)
    result = Orchestrator(
        TEMPLATE, executors={"llm": _ok}, checkpoints=store, checkpoint_models=[Reco]
    ).resume("r1", accept_unsigned=True)  # unsigned format: explicit since 0.5.1
    assert result.data == {"m": Reco(reco="C"), "l": [1]}


def test_to_dict_keeps_its_0_3_0_shape():
    result = Orchestrator(TEMPLATE, executors={"llm": _ok}).run(
        COMPLEX, data={"m": Reco(reco="A"), "t": (1, 2)}
    )
    out = result.to_dict()["data"]
    assert out["m"] == {"__pydantic__": f"{__name__}:Reco", "data": {"reco": "A"}}
    assert out["t"] == [1, 2]
