"""Phase 3, point 11 : entrée ``.jsonl`` de ``petri-decide run``.

Avant 0.3.1 : un ``.jsonl`` inexistant était traité comme un texte (code 0, un run sur
la chaîne « demandes.jsonl ») ; l'``id`` des lignes n'était pas utilisé comme ``run_id``
(``resume`` impossible à relier à une ligne).
"""

from __future__ import annotations

import json

from helpers import TEMPLATE
from test_cli import call


def test_missing_jsonl_file_is_an_error(tmp_path):
    code, out, err = call("run", TEMPLATE, tmp_path / "absent.jsonl")
    assert code == 2
    assert "fichier introuvable" in out + err
    assert "final_state" not in out


def test_line_ids_become_run_ids(tmp_path):
    source = tmp_path / "demandes.jsonl"
    source.write_text(
        '{"id": "dossier-1", "text": "Résume ce paragraphe."}\n'
        '{"id": 42, "text": "Résume ce texte."}\n'
        '{"text": "Résume encore."}\n'
    )
    checkpoints = tmp_path / "ck"
    code, out, _ = call("run", TEMPLATE, source, "--checkpoints", checkpoints)
    assert code == 0
    rows = [json.loads(line) for line in out.splitlines()]
    assert [r["run_id"] for r in rows[:2]] == ["dossier-1", "42"]
    assert rows[2]["id"] == 3 and rows[2]["run_id"] not in ("3", "dossier-1")
    assert (checkpoints / "dossier-1.json").exists() and (checkpoints / "42.json").exists()
    # le même fichier relancé : les runs existent déjà, rien n'est rejoué en double
    code, out, _ = call("run", TEMPLATE, source, "--checkpoints", checkpoints)
    assert code == 1 and "déjà" in out


def test_invalid_or_duplicate_ids_are_refused(tmp_path):
    bad = tmp_path / "bad.jsonl"
    bad.write_text('{"id": "../evil", "text": "x"}\n')
    code, out, err = call("run", TEMPLATE, bad)
    assert code == 2 and "bad.jsonl:1" in out + err and "run_id" in out + err
    dup = tmp_path / "dup.jsonl"
    dup.write_text('{"id": "a", "text": "x"}\n{"id": "a", "text": "y"}\n')
    code, out, err = call("run", TEMPLATE, dup)
    assert code == 2 and "déjà utilisé ligne 1" in out + err
