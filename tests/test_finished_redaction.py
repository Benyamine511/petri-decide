"""Phase 3, item 14 b: option not to keep the raw data of a finished run.

In 0.3.0, the final checkpoint always kept the text, the data, the outputs and the error
messages in clear text.
"""

from __future__ import annotations

import json

import pytest

from helpers import TEMPLATE
from petri_decide import FileCheckpointStore, Orchestrator

TEXT = "Résume le dossier de Jean Dupont, IBAN FR76 3000 6000 0112 3456 7890 189."


def test_finished_checkpoint_can_drop_raw_data(tmp_path):
    store = FileCheckpointStore(tmp_path)
    orch = Orchestrator(TEMPLATE, checkpoints=store, keep_finished_data=False)
    result = orch.run(TEXT, run_id="r1", data={"client": "Jean Dupont"})
    assert result.ok and result.data["client"] == "Jean Dupont"  # the result stays complete
    raw = (tmp_path / "r1.json").read_text(encoding="utf-8")
    assert "Jean" not in raw and "FR76" not in raw
    saved = json.loads(raw)
    assert saved["finished"] and saved["redacted"] and saved["path"] == list(result.path)
    again = orch.resume("r1")
    assert again.final_state == result.final_state and again.path == result.path
    assert dict(again.data) == {} and again.output is None


def test_default_erases_finished_data_since_0_5_1(tmp_path):
    store = FileCheckpointStore(tmp_path)
    Orchestrator(TEMPLATE, checkpoints=store).run(TEXT, run_id="r1", data={"client": "Jean"})
    saved = store.load("r1")
    assert saved["text"] == "" and saved["data"] == {} and saved["redacted"]


def test_keep_finished_data_is_opt_in(tmp_path):
    store = FileCheckpointStore(tmp_path)
    orch = Orchestrator(TEMPLATE, checkpoints=store, keep_finished_data=True)
    orch.run(TEXT, run_id="r1", data={"client": "Jean"})
    saved = store.load("r1")
    assert saved["text"] == TEXT and saved["data"] == {"client": "Jean"}
    assert "redacted" not in saved


def test_unfinished_run_keeps_what_resume_needs(tmp_path):
    class Crash(BaseException):
        pass

    def crash(task):
        raise Crash()

    store = FileCheckpointStore(tmp_path)
    orch = Orchestrator(
        TEMPLATE, executors={"llm": crash}, checkpoints=store, keep_finished_data=False
    )
    with pytest.raises(Crash):
        orch.run("Compare A et B et recommande la meilleure.", run_id="r2")
    assert store.load("r2")["text"].startswith("Compare")
