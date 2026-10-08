"""I5 (b) : ``net.max_calls`` est appliqué à l'exécution, pas seulement prouvé.

Avant 0.3.1, la borne n'était vérifiée que par ``verify`` : un réseau non vérifié
(``require_verified=False``), repris avec ``force=True`` après un changement de
configuration, ou un exécutant qui compte après coup, pouvait la dépasser sans que
rien ne l'arrête.
"""

from __future__ import annotations

import pytest

from helpers import TEMPLATE, fan_config, load_yaml
from petri_decide import BudgetExceeded, ExecutionError, Orchestrator, RunError

COMPLEX = "Compare A et B et recommande la meilleure."


def _template(max_calls):
    config = load_yaml(TEMPLATE)
    config["net"]["max_calls"] = max_calls
    return config


def test_unverified_net_cannot_exceed_its_call_budget():
    """Le modèle échoue deux fois ; la relance dépasserait net.max_calls = 1."""
    calls = []

    def llm(task):
        task.charge()
        calls.append(1)
        raise ExecutionError("sortie invalide")

    orch = Orchestrator(_template(1), executors={"llm": llm}, require_verified=False)
    assert not orch.verify(smoke=False).ok  # la preuve signale déjà le dépassement
    result = orch.run(COMPLEX)
    assert len(calls) == 1 and result.calls == 1
    assert any("budget d'appels du run épuisé" in e for e in result.errors)


def test_budget_is_shared_by_a_parallel_batch():
    config = fan_config()
    config["net"]["max_calls"] = 1
    seen = {}

    def worker(name):
        def run(task):
            seen[name] = task.max_calls
            if task.max_calls:
                task.charge()
            return name

        return run

    transitions = config["net"]["transitions"]
    for branch in ("a", "b"):  # un échec mène quand même au fan-in
        transitions[f"{branch}_failed"] = {
            "pre": {f"{branch}_in": 1},
            "post": {f"{branch}_done": 1},
        }
        transitions[f"run_{branch}"]["on_failure"] = f"{branch}_failed"
    result = Orchestrator(
        config, executors={"ea": worker("A"), "eb": worker("B")}, require_verified=False
    ).run("x")
    assert result.calls == 1
    assert seen == {"A": 1}  # run_b n'a plus de budget : non appelé
    assert any("run_b" in e and "épuisé" in e for e in result.errors)


def test_executor_counting_after_the_fact_stops_the_run():
    def chatty(task):
        task.record(5)  # 5 appels faits sans demander (limite de la transition : 1)

    orch = Orchestrator(_template(3), executors={"llm": chatty}, require_verified=False)
    with pytest.raises(RunError, match=r"net.max_calls \(3\) dépassé"):
        orch.run(COMPLEX)


def test_verified_net_is_unchanged():
    calls = []

    def llm(task):
        task.charge()
        calls.append(task.max_calls)
        return "ok"

    result = Orchestrator(TEMPLATE, executors={"llm": llm}).run(COMPLEX)
    assert calls == [1] and result.calls == 1 and not result.errors
    assert issubclass(BudgetExceeded, ExecutionError)
