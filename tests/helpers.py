"""Outils partagés par les tests."""

from __future__ import annotations

import copy
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

import yaml

from petri_decide import LabelSpec

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "src" / "petri_decide" / "templates" / "workflow.yaml"
EXAMPLES = ROOT / "examples"
CLAIMS_DIR = EXAMPLES / "claims"
CLAIMS = CLAIMS_DIR / "claims.yaml"


def load_yaml(path: Path) -> dict[str, Any]:
    return dict(yaml.safe_load(path.read_text(encoding="utf-8")))


class FixedRouter:
    """Routeur de test : probabilités fixes ou calculées à partir du texte."""

    def __init__(
        self,
        probabilities: Mapping[str, Any] | None = None,
        fn: Callable[[str], Any] | None = None,
    ) -> None:
        self._probabilities = probabilities
        self._fn = fn
        self.calls: list[str] = []

    def probabilities(self, text: str, labels: Sequence[LabelSpec], instruction: str) -> Any:
        self.calls.append(text)
        if self._fn is not None:
            return self._fn(text)
        return dict(self._probabilities or {})


def base_config() -> dict[str, Any]:
    """Workflow minimal : tri → exécution (avec échec) → revue humaine."""
    return copy.deepcopy(
        {
            "net": {
                "places": ["request", "work", "review", "done", "rejected"],
                "initial": {"request": 1},
                "terminal": ["done", "rejected"],
                "transitions": {
                    "go": {"pre": {"request": 1}, "post": {"work": 1}},
                    "to_review": {"pre": {"request": 1}, "post": {"review": 1}},
                    "bad_input": {"pre": {"request": 1}, "post": {"rejected": 1}},
                    "execute": {
                        "pre": {"work": 1},
                        "post": {"done": 1},
                        "executor": "worker",
                        "on_failure": "execute_failed",
                    },
                    "execute_failed": {"pre": {"work": 1}, "post": {"review": 1}},
                    "approve": {"pre": {"review": 1}, "post": {"done": 1}, "human": "approve"},
                    "reject": {"pre": {"review": 1}, "post": {"rejected": 1}, "human": "reject"},
                },
            },
            "routing": {
                "name": "tri",
                "source": "request",
                "fallback": "to_review",
                "error": "bad_input",
                "tau": 0.6,
                "labels": {
                    "auto": {"transition": "go", "keywords": ["calcul"]},
                    "manuel": {"transition": "to_review", "keywords": ["plainte"]},
                },
            },
            "executors": {"worker": {"type": "echo"}},
        }
    )


def fan_config(parallel: bool = True) -> dict[str, Any]:
    """Fan-out vers deux exécutants indépendants puis fan-in, sans routage."""
    return {
        "net": {
            "places": ["request", "a_in", "b_in", "a_done", "b_done", "done"],
            "initial": {"request": 1},
            "terminal": ["done"],
            "parallel": parallel,
            "transitions": {
                "split": {"pre": {"request": 1}, "post": {"a_in": 1, "b_in": 1}},
                "run_a": {
                    "pre": {"a_in": 1},
                    "post": {"a_done": 1},
                    "executor": "ea",
                    "store": "a",
                },
                "run_b": {
                    "pre": {"b_in": 1},
                    "post": {"b_done": 1},
                    "executor": "eb",
                    "store": "b",
                },
                "join": {"pre": {"a_done": 1, "b_done": 1}, "post": {"done": 1}},
            },
        }
    }


def cycle_config() -> dict[str, Any]:
    """Réseau qui boucle à l'infini (ba a priorité sur finish)."""
    return {
        "net": {
            "places": ["request", "a", "b", "done"],
            "initial": {"request": 1},
            "terminal": ["done"],
            "transitions": {
                "start": {"pre": {"request": 1}, "post": {"a": 1}},
                "ab": {"pre": {"a": 1}, "post": {"b": 1}},
                "ba": {"pre": {"b": 1}, "post": {"a": 1}},
                "finish": {"pre": {"b": 1}, "post": {"done": 1}, "priority": -1},
            },
        }
    }
