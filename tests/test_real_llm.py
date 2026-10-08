"""Real test of the examples/llm example (Scaleway by default): skipped without PETRI_REAL_LLM=1.

    PETRI_REAL_LLM=1 SCW_SECRET_KEY=... pytest tests/test_real_llm.py

A single request: the comparison, routed to the ``llm`` executor.
"""

from __future__ import annotations

import os

import pytest

import petri_decide
from helpers import EXAMPLES

WORKFLOW = EXAMPLES / "llm" / "workflow.yaml"

pytestmark = [
    pytest.mark.real,
    pytest.mark.skipif(
        os.environ.get("PETRI_REAL_LLM") != "1" or not os.environ.get("SCW_SECRET_KEY"),
        reason="real test: PETRI_REAL_LLM=1 and SCW_SECRET_KEY required",
    ),
]


def test_real_llm_answers_the_comparison():
    workflow = petri_decide.load(WORKFLOW)
    result = workflow.run("Compare les offres A et B et recommande la meilleure.")
    assert result.path[:2] == ("route_llm", "run_llm")
    assert result.final_state == "deployed" and result.errors == ()
    assert result.calls == 1
    assert isinstance(result.output, str) and len(result.output.strip()) > 20
