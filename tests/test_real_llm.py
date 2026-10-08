"""Test réel de l'exemple examples/llm (Scaleway par défaut) : ignoré sans PETRI_REAL_LLM=1.

    PETRI_REAL_LLM=1 SCW_SECRET_KEY=... pytest tests/test_real_llm.py

Une seule requête : la comparaison, routée vers l'exécutant ``llm``.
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
        reason="test réel : PETRI_REAL_LLM=1 et SCW_SECRET_KEY requis",
    ),
]


def test_real_llm_answers_the_comparison():
    workflow = petri_decide.load(WORKFLOW)
    result = workflow.run("Compare les offres A et B et recommande la meilleure.")
    assert result.path[:2] == ("route_llm", "run_llm")
    assert result.final_state == "deployed" and result.errors == ()
    assert result.calls == 1
    assert isinstance(result.output, str) and len(result.output.strip()) > 20
