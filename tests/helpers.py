"""Tools shared by the tests."""

from __future__ import annotations

import copy
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

import yaml

from petri_decide import LabelSpec

ROOT = Path(__file__).resolve().parents[1]
REPO_URL = "https://github.com/Benyamine511/petri-decide"
CONTACT_EMAIL = "mazouni.benyamine0@gmail.com"
TEMPLATE = ROOT / "src" / "petri_decide" / "templates" / "workflow.yaml"
EXAMPLES = ROOT / "examples"
CLAIMS_DIR = EXAMPLES / "claims"
CLAIMS = CLAIMS_DIR / "claims.yaml"


def load_yaml(path: Path) -> dict[str, Any]:
    return dict(yaml.safe_load(path.read_text(encoding="utf-8")))


class FixedRouter:
    """Test router: fixed probabilities or computed from the text."""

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
    """Minimal workflow: triage → execution (with failure) → human review."""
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
    """Fan-out to two independent executors then fan-in, without routing."""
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
    """Net that loops forever (ba has priority over finish)."""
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


def crash_after_effect_send(root: str, net: dict[str, Any]) -> None:
    """Child process: run ``net`` (executor ``bank``) and exit after the effect is sent."""
    import test_effects_processes as processes
    from petri_decide import FileCheckpointStore, FileEffectStore, Idempotent, Orchestrator

    bank = processes.Ledger(root, "after_send")
    with Orchestrator(
        net,
        executors={"bank": Idempotent(bank, FileEffectStore(Path(root) / "effects"))},
        checkpoints=FileCheckpointStore(Path(root) / "cp"),
    ) as orch:
        orch.run("synthetic request", run_id="r1")
