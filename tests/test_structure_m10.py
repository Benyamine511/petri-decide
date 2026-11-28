"""RevueCode m10 (0.5.1): the "god modules" are split into focused components.

``orchestrator.py`` delegates the audit emission (``AuditEmitter``), the checkpoints
(``CheckpointManager``: save, restore, claim, retention) and the execution steps
(``BatchRunner``) to ``petri_decide._run``; ``config/loader.py`` is split by section.
The behavior is unchanged (the whole suite is the regression net); these tests pin the
structure and check that each component works on its own.
"""

from __future__ import annotations

import importlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from petri_decide import Orchestrator
from petri_decide.audit.chain import AuditHasher
from petri_decide.audit.events import RUN_STARTED, AuditEvent
from petri_decide.persistence.store import MemoryCheckpointStore

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "petri_decide"

CONFIG = {
    "net": {
        "places": ["start", "done"],
        "initial": {"start": 1},
        "terminal": ["done"],
        "transitions": {"go": {"pre": {"start": 1}, "post": {"done": 1}}},
    }
}


def _lines(relative: str) -> int:
    return len((SRC / relative).read_text(encoding="utf-8").splitlines())


@pytest.mark.parametrize(
    ("relative", "limit"), [("orchestrator.py", 700), ("config/loader.py", 400)]
)
def test_god_modules_are_split(relative, limit):
    assert _lines(relative) <= limit


@pytest.mark.parametrize(
    ("module", "names"),
    [
        ("petri_decide._run.state", ["RunState", "Execution", "Counters"]),
        ("petri_decide._run.emitter", ["AuditEmitter"]),
        ("petri_decide._run.checkpoints", ["CheckpointManager"]),
        ("petri_decide._run.batch", ["BatchRunner"]),
        ("petri_decide._run.assembly", ["build_gates", "build_executors", "build_humans"]),
        ("petri_decide.config.reading", ["read_config_file"]),
        ("petri_decide.config.primitives", ["_mapping", "_name", "_weights"]),
        ("petri_decide.config.points", ["_parse_points"]),
        ("petri_decide.config.net", ["_parse_transitions", "_classify", "_parse_budgets"]),
        ("petri_decide.config.actors", ["_parse_actors"]),
    ],
)
def test_components_live_in_their_own_module(module, names):
    loaded = importlib.import_module(module)
    for name in names:
        assert name in loaded.__all__
        assert getattr(loaded, name).__module__ == module


def test_orchestrator_delegates_to_the_components():
    from petri_decide._run.batch import BatchRunner
    from petri_decide._run.checkpoints import CheckpointManager
    from petri_decide._run.emitter import AuditEmitter

    with Orchestrator(CONFIG, checkpoints=MemoryCheckpointStore()) as orch:
        assert isinstance(orch._emitter, AuditEmitter)
        assert isinstance(orch._checkpointing, CheckpointManager)
        assert isinstance(orch._runner, BatchRunner)
        assert orch.run("x").final_state == "done"


def test_audit_emitter_chains_on_its_own():
    from petri_decide._run.emitter import AuditEmitter
    from petri_decide._run.state import RunState

    from petri_decide.execution.task import Task

    events: list[AuditEvent] = []

    class Sink:
        def emit(self, event):
            events.append(event)

    emitter = AuditEmitter(
        (Sink(),), AuditHasher(None), clock=lambda: 1.0, config_hash="c", reserved=False
    )
    state = RunState(task=Task(run_id="r", text="t"), marking={}, input_hash="h")
    emitter.emit(state, RUN_STARTED)
    emitter.emit(state, RUN_STARTED)
    assert [e.seq for e in events] == [1, 2]
    assert events[1].prev_hash == events[0].hash != events[1].hash == state.last_hash
    assert emitter.unkeyed is True


def test_checkpoint_manager_round_trips_a_state_on_its_own():
    from petri_decide._run.checkpoints import CheckpointManager
    from petri_decide._run.state import RunState

    from petri_decide.config.loader import load_config
    from petri_decide.execution.task import Task

    config = load_config(CONFIG)
    store = MemoryCheckpointStore()
    manager = CheckpointManager(store, AuditHasher(None), config, models={}, seq_block=9)
    state = RunState(
        task=Task(run_id="r1", text="hello", data={"k": 1}),
        marking={"start": 1, "done": 0},
        input_hash="h",
        path=["go"],
    )
    manager.save(state)
    assert state.seq_reserved == 9
    restored = manager.load("r1", force=False)
    assert (restored.task.text, restored.task.data, restored.path) == ("hello", {"k": 1}, ["go"])
    assert manager.purge() == []  # no retention configured


def test_split_modules_keep_a_low_complexity():
    sibling = Path(sys.executable).with_name("ruff")
    ruff = str(sibling) if sibling.exists() else (shutil.which("ruff") or str(sibling))
    if not Path(ruff).exists():  # pragma: no cover - ruff is a dev dependency
        pytest.skip("ruff not installed")
    targets = [
        SRC / "orchestrator.py",
        SRC / "config",
        *(p for p in [SRC / "_run"] if p.exists()),
    ]
    result = subprocess.run(
        [
            ruff,
            "check",
            "--no-cache",
            "--select",
            "C901",
            "--config",
            "lint.mccabe.max-complexity=10",
            "--output-format",
            "concise",
            *map(str, targets),
        ],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "NO_COLOR": "1"},
    )
    assert result.returncode == 0, result.stdout
    assert (SRC / "_run").is_dir()


def test_no_french_message_left_in_the_checkpoint_errors():
    found = [p.name for p in SRC.rglob("*.py") if "checkpoint incomplet" in p.read_text("utf-8")]
    assert found == []
