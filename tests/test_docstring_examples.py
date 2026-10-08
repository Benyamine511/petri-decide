"""Les exemples des docstrings (``>>>``) s'exécutent et affichent ce qui est écrit.

Chaque module du paquet est importé et ses doctests sont joués : un exemple de
docstring qui ne correspond plus au comportement fait échouer la suite.
"""

from __future__ import annotations

import doctest
import importlib
import io
import pkgutil

import pytest

import petri_decide

MODULES = [
    "petri_decide",
    *sorted(info.name for info in pkgutil.walk_packages(petri_decide.__path__, "petri_decide.")),
]


def _doctests(name: str) -> list[doctest.DocTest]:
    module = importlib.import_module(name)
    return [test for test in doctest.DocTestFinder().find(module) if test.examples]


WITH_EXAMPLES = [name for name in MODULES if _doctests(name)]


def test_public_entry_points_have_examples():
    names = {test.name for module in WITH_EXAMPLES for test in _doctests(module)}
    for expected in (
        "petri_decide",
        "petri_decide._entry.load",
        "petri_decide._entry.example_config",
        "petri_decide.orchestrator.Orchestrator.decide",
        "petri_decide.audit.chain.verify_audit",
        "petri_decide.verify.explorer.verify_net",
        "petri_decide.routing.keyword.KeywordRouter",
        "petri_decide.execution.secrets.Secret",
    ):
        assert expected in names


@pytest.mark.parametrize("name", WITH_EXAMPLES)
def test_docstring_examples_run(name, monkeypatch):
    monkeypatch.delenv("PETRI_AUDIT_KEY", raising=False)
    report = io.StringIO()
    runner = doctest.DocTestRunner(optionflags=doctest.ELLIPSIS)
    for test in _doctests(name):
        runner.run(test, out=report.write)
    assert runner.failures == 0, report.getvalue()
