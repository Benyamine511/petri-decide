"""Shared test fixtures."""

from __future__ import annotations

import pytest

from petri_decide.routing import gliner


@pytest.fixture(autouse=True)
def _no_shared_gliner_model_between_tests():
    """GLiNER models are shared per process: a fake loaded by one test must not leak.

    Without this, the order chosen by pytest-xdist could hand a test the fake model of
    another test (``KeyError`` on its own ``seen`` record).
    """
    gliner.clear_shared_models()
    yield
    gliner.clear_shared_models()
