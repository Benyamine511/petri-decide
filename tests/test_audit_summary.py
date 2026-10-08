"""Phase 3, point 18 : résumé d'``audit-verify`` sans ambiguïté sur la clé.

Avant 0.3.1, le résumé décrivait la clé *de vérification*, pas le fichier : un audit
signé HMAC vérifié sans clé s'affichait « Audit ALTÉRÉ OU INVALIDE … SHA-256 (sans
clé) », comme si le fichier avait été falsifié et n'était pas signé, avec en plus
l'avertissement « chaînage SHA-256 sans clé ».
"""

from __future__ import annotations

from test_audit_chain import KEY, _api, _cli, _write_audit


def test_signed_file_verified_with_key(tmp_path):
    path = tmp_path / "audit.jsonl"
    _write_audit(path, audit_key=KEY)
    report = _api()(path, key=KEY)
    assert report.ok and report.file_mode == "hmac-sha256" and not report.key_missing
    assert "fichier signé HMAC-SHA256, vérifié avec clé" in report.summary()
    assert report.to_dict()["file_mode"] == "hmac-sha256"


def test_signed_file_without_key_is_not_called_tampered(tmp_path, monkeypatch):
    monkeypatch.delenv("PETRI_AUDIT_KEY", raising=False)
    path = tmp_path / "audit.jsonl"
    _write_audit(path, audit_key=KEY)
    code, text = _cli("audit-verify", path)
    assert code == 1  # toujours un échec : rien n'est authentifié
    first = text.splitlines()[0]
    assert "NON AUTHENTIFIÉ (clé absente)" in first and "ALTÉRÉ" not in first
    assert "signatures NON vérifiées (aucune clé fournie)" in first
    assert "SHA-256 (sans clé)" not in text and "chaînage SHA-256 sans clé" not in text
    assert "PETRI_AUDIT_KEY" in text


def test_plain_file_says_verified_without_key(tmp_path, monkeypatch):
    monkeypatch.delenv("PETRI_AUDIT_KEY", raising=False)
    path = tmp_path / "audit.jsonl"
    _write_audit(path)
    report = _api()(path)
    assert report.ok and report.file_mode == "sha256"
    assert "fichier chaîné SHA-256 sans signature, vérifié sans clé" in report.summary()


def test_plain_file_with_a_key_is_a_downgrade(tmp_path):
    path = tmp_path / "audit.jsonl"
    _write_audit(path)
    report = _api()(path, key=KEY)
    assert not report.ok
    first = report.summary().splitlines()[0]
    assert "ALTÉRÉ OU INVALIDE" in first and "alors qu'une clé est fournie" in first
