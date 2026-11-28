"""Phase 3, item 1: the view of an executor is deeply read-only.

In 0.3.0, only the root of ``task.data`` was protected (``MappingProxyType``): an
executor could modify a nested dictionary or list and change the state of the run,
including the one seen by a parallel executor (scenario r07 G).
"""

from __future__ import annotations

import copy
import json

import pytest
from pydantic import BaseModel

from helpers import fan_config
from petri_decide import Orchestrator, Task

DATA = {"dossier": {"montant": 5000, "pieces": ["facture"]}, "liste": [], "tags": {"a"}}


class Reco(BaseModel):
    reco: str


def _view(data=None, output=None):
    task = Task("r", "x", data=copy.deepcopy(data if data is not None else DATA), output=output)
    return task, task.view("t", 1)[0]


MUTATIONS = {
    "dict imbriqué": lambda v: v.data["dossier"].__setitem__("montant", 0),
    "dict update": lambda v: v.data["dossier"].update(montant=0),
    "dict pop": lambda v: v.data["dossier"].pop("montant"),
    "liste imbriquée": lambda v: v.data["dossier"]["pieces"].append("faux"),
    "liste +=": lambda v: v.data["liste"].__iadd__(["x"]),
    "liste tri": lambda v: v.data["dossier"]["pieces"].sort(),
    "ensemble": lambda v: v.data["tags"].add("b"),
}


@pytest.mark.parametrize("name", sorted(MUTATIONS))
def test_nested_values_cannot_be_modified(name):
    task, view = _view()
    with pytest.raises(
        (TypeError, AttributeError), match="read-only view|has no attribute 'add'"
    ) as info:
        MUTATIONS[name](view)
    if isinstance(info.value, TypeError) and name != "ensemble":
        assert "read-only" in str(info.value) and "store" in str(info.value)
    assert task.data == DATA


def test_frozen_values_stay_easy_to_use():
    _, view = _view()
    dossier = view.data["dossier"]
    assert isinstance(dossier, dict) and isinstance(dossier["pieces"], list)
    assert json.loads(json.dumps(view.data["dossier"])) == DATA["dossier"]
    mutable = copy.deepcopy(dossier)
    mutable["montant"] = 1  # copie modifiable
    assert type(mutable) is dict and dict(dossier)["montant"] == 5000
    assert [*dossier["pieces"], "x"] == ["facture", "x"]


def test_objects_are_private_copies():
    task, view = _view(data={"m": Reco(reco="A")}, output=Reco(reco="B"))
    view.data["m"].reco = "modifié"
    view.output.reco = "modifié"
    assert task.data["m"].reco == "A" and task.output.reco == "B"


def test_parallel_executor_cannot_change_what_the_other_sees():
    """Scenario r07 G: ea modifies, eb reads (parallel execution)."""
    seen = {}

    def ea(task):
        task.data["dossier"]["montant"] = 0
        return "A"

    def eb(task):
        seen["montant"] = task.data["dossier"]["montant"]
        return "B"

    config = fan_config()
    transitions = config["net"]["transitions"]
    config["net"]["places"].append("a_ko")
    transitions["a_failed"] = {"pre": {"a_in": 1}, "post": {"a_done": 1}}
    transitions["run_a"]["on_failure"] = "a_failed"
    result = Orchestrator(config, executors={"ea": ea, "eb": eb}).run(
        "x", data={"dossier": {"montant": 5000}}
    )
    assert result.data["dossier"] == {"montant": 5000}
    assert seen == {"montant": 5000}
    assert any("read-only" in e for e in result.errors)
