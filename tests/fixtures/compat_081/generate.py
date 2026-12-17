"""Regenerate the petri-decide 0.8.1 compatibility fixtures of this folder.

Run it with the **0.8.1** sources first on the path, never with the current version::

    git archive v0.8.1-commit src | tar -x -C /tmp/v081    # e68f49d
    PYTHONPATH=/tmp/v081/src python tests/fixtures/compat_081/generate.py

Synthetic data only: the audit key below is a test value, the texts are invented. The
files are committed; the tests read them and never call this script.
"""

from __future__ import annotations

import contextlib
import json
import shutil
import sys
from pathlib import Path

import petri_decide
from petri_decide import (
    FileCheckpointStore,
    FileReceiptStore,
    Idempotent,
    JsonlAuditSink,
    Orchestrator,
    example_config,
)

HERE = Path(__file__).resolve().parent
# Synthetic key, for these fixtures only (never a real secret).
KEY = "synthetic-test-only-audit-key-0f7c2a9d4e6b8a1c3d5e7f9a0b2c4d6e"
TEXT = "Compare les offres A et B et recommande la meilleure."


class Crash(BaseException):
    """Abrupt stop of the process (not an Exception: nothing catches it)."""


class RecordingStore(FileCheckpointStore):
    """File store that also keeps a copy of every checkpoint it writes."""

    def __init__(self, directory: Path) -> None:
        super().__init__(directory)
        self.history: list[dict] = []

    def save(self, run_id: str, state: dict) -> None:
        self.history.append(json.loads(json.dumps(state)))
        super().save(run_id, state)


def crashing_llm(task: object) -> str:
    raise Crash


def ok_llm(task: object) -> str:
    return "ok"


def main() -> None:
    if petri_decide.__version__ != "0.8.1":
        sys.exit(f"run with petri-decide 0.8.1 on the path, not {petri_decide.__version__}")
    for name in ("checkpoints", "receipts", "audit.jsonl", "audit.jsonl.head"):
        target = HERE / name
        if target.is_dir():
            shutil.rmtree(target)
        target.unlink(missing_ok=True)
    store = RecordingStore(HERE / "checkpoints")
    audit = JsonlAuditSink(HERE / "audit.jsonl")
    receipts = FileReceiptStore(HERE / "receipts")
    common = {"checkpoints": store, "audit": audit, "audit_key": KEY, "audit_key_env": None}
    # 1. A run interrupted in the middle of its llm step (active run during the upgrade).
    with contextlib.suppress(Crash):
        Orchestrator(example_config(), executors={"llm": crashing_llm}, **common).run(
            TEXT, run_id="compat-interrupted"
        )
    # 2. A finished run whose llm step went through a receipt (Idempotent).
    store.history.clear()
    executor = Idempotent(ok_llm, receipts)
    Orchestrator(example_config(), executors={"llm": executor}, **common).run(
        TEXT, run_id="compat-finished"
    )
    audit.close()
    # An earlier, validly signed checkpoint of the finished run (after its first step).
    stale = next(c for c in store.history if c["path"] and not c["finished"])
    (HERE / "compat-finished.earlier.json").write_text(json.dumps(stale), encoding="utf-8")


if __name__ == "__main__":
    main()
