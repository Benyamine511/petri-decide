"""Phase 4 (B) : API publique courte et stable.

Avant 0.4 : il fallait connaître ``Orchestrator`` et fournir son propre workflow ; aucun
hello world ne tournait sans écrire de fichier. Désormais ``petri_decide.load(...)`` et
``petri_decide.example_config()`` ; ``__all__``, docstrings et ``py.typed`` sont vérifiés.
"""

from __future__ import annotations

import inspect
import os
import subprocess
import sys
import tomllib

import petri_decide
from helpers import EXAMPLES, ROOT, TEMPLATE
from petri_decide import Orchestrator, example_config, load

HELLO = EXAMPLES / "hello.py"


def test_load_returns_a_verified_orchestrator_and_forwards_options():
    calls = []
    workflow = load(example_config(), executors={"llm": lambda task: calls.append(1) or "ok"})
    assert isinstance(workflow, Orchestrator) and workflow.verified
    assert workflow.run("Compare les offres A et B").output == "ok" and calls == [1]


def test_example_config_is_the_bundled_template():
    path = example_config()
    assert path.is_file() and path.read_text(encoding="utf-8") == TEMPLATE.read_text(
        encoding="utf-8"
    )


def test_all_is_unique_and_resolvable():
    names = petri_decide.__all__
    assert len(names) == len(set(names))  # l'ordre est vérifié par ruff (RUF022)
    for name in names:
        assert hasattr(petri_decide, name), name
    namespace: dict[str, object] = {}
    exec("from petri_decide import *", namespace)
    assert {"load", "example_config", "Orchestrator", "Result"} <= set(namespace)


def test_every_public_name_and_method_has_a_docstring():
    missing = []
    for name in petri_decide.__all__:
        obj = getattr(petri_decide, name)
        if not (inspect.isclass(obj) or inspect.isfunction(obj)):
            continue
        if not (obj.__doc__ or "").strip():
            missing.append(name)
        if inspect.isclass(obj):
            for attr, value in vars(obj).items():
                if attr.startswith("_"):
                    continue
                func = value.fget if isinstance(value, property) else value
                func = getattr(func, "__func__", func)
                if inspect.isfunction(func) and not (func.__doc__ or "").strip():
                    missing.append(f"{name}.{attr}")
    assert missing == []


def test_py_typed_is_shipped():
    assert (ROOT / "src" / "petri_decide" / "py.typed").is_file()
    setuptools = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"]
    assert "py.typed" in setuptools["setuptools"]["package-data"]["petri_decide"]


def test_hello_world_runs_as_is_without_any_key():
    code_lines = [line for line in HELLO.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(code_lines) <= 10
    env = {k: v for k, v in os.environ.items() if not k.endswith(("_KEY", "_TOKEN", "_SECRET"))}
    proc = subprocess.run(
        [sys.executable, str(HELLO)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=60,
        cwd=str(ROOT.parent),
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.splitlines() == [
        "Résume ce paragraphe. → deployed (route_simple > run_simple > approve)",
        "Compare les offres A et B et recommande la meilleure. → deployed "
        "(route_llm > run_llm > approve)",
    ]
