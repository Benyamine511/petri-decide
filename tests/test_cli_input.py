"""Phase 3, item 11: ``.jsonl`` input of ``petri-decide run``.

In 0.3.0: a missing ``.jsonl`` was handled as a text (exit code 0, one run on the string
"demandes.jsonl"); the ``id`` of the lines was not used as ``run_id`` (``resume``
impossible to relate to a line).
"""

from __future__ import annotations

import json

from helpers import TEMPLATE
from test_cli import call


def test_missing_jsonl_file_is_an_error(tmp_path):
    code, out, err = call("run", TEMPLATE, tmp_path / "absent.jsonl", "--allow-approve-all")
    assert code == 2
    assert "file not found" in out + err
    assert "final_state" not in out


def test_line_ids_become_run_ids(tmp_path):
    source = tmp_path / "demandes.jsonl"
    source.write_text(
        '{"id": "dossier-1", "text": "Résume ce paragraphe."}\n'
        '{"id": 42, "text": "Résume ce texte."}\n'
        '{"text": "Résume encore."}\n',
        encoding="utf-8",
    )
    checkpoints = tmp_path / "ck"
    code, out, _ = call(
        "run", TEMPLATE, source, "--checkpoints", checkpoints, "--allow-approve-all"
    )
    assert code == 0
    rows = [json.loads(line) for line in out.splitlines()]
    assert [r["run_id"] for r in rows[:2]] == ["dossier-1", "42"]
    assert rows[2]["id"] == 3 and rows[2]["run_id"] not in ("3", "dossier-1")
    assert (checkpoints / "dossier-1.json").exists() and (checkpoints / "42.json").exists()
    # the same file started again: the runs already exist, nothing is replayed twice
    code, out, _ = call(
        "run", TEMPLATE, source, "--checkpoints", checkpoints, "--allow-approve-all"
    )
    assert code == 1 and "already" in out


def test_invalid_or_duplicate_ids_are_refused(tmp_path):
    bad = tmp_path / "bad.jsonl"
    bad.write_text('{"id": "../evil", "text": "x"}\n')
    code, out, err = call("run", TEMPLATE, bad, "--allow-approve-all")
    assert code == 2 and "bad.jsonl:1" in out + err and "run_id" in out + err
    dup = tmp_path / "dup.jsonl"
    dup.write_text('{"id": "a", "text": "x"}\n{"id": "a", "text": "y"}\n')
    code, out, err = call("run", TEMPLATE, dup, "--allow-approve-all")
    assert code == 2 and "already used on line 1" in out + err
