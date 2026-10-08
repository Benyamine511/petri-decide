"""Phase 4 : les classes de sortie annotées des exécutants sont restaurables d'office.

Avant 0.4 : seule une classe déclarée en ``output_model`` / ``output_type`` (ou dans
``checkpoint_models``) pouvait être restaurée d'un checkpoint ; une fonction Python
``def analyser(t) -> Analyse`` obligeait à répéter ``checkpoint_models=[Analyse]`` pour
reprendre un run dans un nouveau processus.
"""

from __future__ import annotations

import pytest
from pydantic import BaseModel

from helpers import TEMPLATE, load_yaml
from petri_decide import FileCheckpointStore, Orchestrator
from petri_decide.persistence.codec import executor_models

COMPLEX = "Compare les offres A et B et recommande la meilleure."


class Reco(BaseModel):
    reco: str


class Crash(BaseException):  # traverse l'orchestrateur (simule un crash du processus)
    pass


def _crashed(store):
    def boom(task):
        raise Crash()

    with pytest.raises(Crash):
        Orchestrator(TEMPLATE, executors={"llm": boom}, checkpoints=store).run(
            COMPLEX, run_id="r1", data={"m": Reco(reco="B")}
        )


def annotated(task) -> Reco:
    task.charge(1)
    return Reco(reco="ok")


def optional(task) -> Reco | None:
    return None


def many(task) -> list[Reco]:
    return []


class Callable:
    def __call__(self, task) -> dict[str, Reco]:
        return {}


def unresolvable(task) -> TypeInconnue:  # noqa: F821
    return None


@pytest.mark.parametrize("executor", [annotated, optional, many, Callable()])
def test_annotations_are_discovered(executor):
    assert Reco in executor_models(executor)


def test_unresolvable_or_plain_annotations_are_ignored():
    assert [c for c in executor_models(unresolvable) if c is not None] == []
    assert Reco not in executor_models(lambda t: "ok")


@pytest.mark.parametrize("executor", [annotated, Callable()])
def test_resume_without_checkpoint_models(tmp_path, executor):
    store = FileCheckpointStore(tmp_path)
    _crashed(store)
    wrapped = executor
    if isinstance(executor, Callable):

        class Wrapped(Callable):
            def __call__(self, task) -> dict[str, Reco]:
                task.charge(1)
                return {}

        wrapped = Wrapped()
    result = Orchestrator(TEMPLATE, executors={"llm": wrapped}, checkpoints=store).resume("r1")
    assert result.data["m"] == Reco(reco="B")


def test_python_executor_from_yaml_resumes_in_a_new_orchestrator(tmp_path):
    (tmp_path / "p4_sorties.py").write_text(
        "from pydantic import BaseModel\n\n"
        "class Analyse(BaseModel):\n    reco: str\n\n"
        "def analyser(task) -> Analyse:\n    task.charge(1)\n    return Analyse(reco='A')\n",
        encoding="utf-8",
    )
    import yaml

    config = load_yaml(TEMPLATE)
    config["executors"]["llm"] = {"type": "python", "callable": "p4_sorties:analyser"}
    path = tmp_path / "wf.yaml"
    path.write_text(yaml.safe_dump(config, allow_unicode=True), encoding="utf-8")
    store = FileCheckpointStore(tmp_path / "ck")
    first = Orchestrator(path, checkpoints=store)
    analyse_cls = type(first.executors["llm"](first_view()))

    def boom(task):
        raise Crash()

    # Crash après le routage, avec une donnée de type Analyse dans la tâche.
    crashing = Orchestrator(path, checkpoints=store)
    crashing.executors["llm"] = boom
    with pytest.raises(Crash):
        crashing.run(COMPLEX, run_id="r2", data={"a": analyse_cls(reco="Z")})
    # Nouvel orchestrateur (comme un nouveau processus), sans checkpoint_models.
    result = Orchestrator(path, checkpoints=store).resume("r2")
    assert result.final_state == "deployed"
    assert result.data["a"] == analyse_cls(reco="Z") and result.output.reco == "A"


def first_view():
    from petri_decide import Task

    return Task("r", "x").view("t", 1)[0]
