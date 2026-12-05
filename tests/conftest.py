"""Shared test fixtures."""

from __future__ import annotations

import os
import sys

import pytest

from petri_decide.routing import gliner

# Child processes of the suite (examples, doc snippets, installed package) write to a
# pipe: on Windows, Python then encodes with the ANSI code page (cp1252), which has
# neither "⚠" nor "→" and turns "é" into a byte the parent cannot decode as UTF-8. A
# console shows Unicode (PEP 528); UTF-8 on the pipe gives the tests the same text.
os.environ.setdefault("PYTHONIOENCODING", "utf-8")


@pytest.fixture(autouse=True)
def _no_shared_gliner_model_between_tests():
    """GLiNER models are shared per process: a fake loaded by one test must not leak.

    Without this, the order chosen by pytest-xdist could hand a test the fake model of
    another test (``KeyError`` on its own ``seen`` record).
    """
    gliner.clear_shared_models()
    yield
    gliner.clear_shared_models()


@pytest.fixture(autouse=True)
def _forget_modules_imported_from_tmp_path(tmp_path_factory):
    """A module imported from a test directory must not stay in ``sys.modules`` (T2-3).

    Otherwise a second run in the same process (IDE runner, ``pytest-repeat``) finds a
    module of the same name already loaded from the previous temporary directory and
    the loader refuses it ("name conflict").
    """
    before = set(sys.modules)
    yield
    base = str(tmp_path_factory.getbasetemp())
    for name in set(sys.modules) - before:
        origin = getattr(sys.modules.get(name), "__file__", None) or ""
        if origin.startswith(base):
            del sys.modules[name]
