"""Phase 3, point 18 : résumé d'``audit-verify`` sans ambiguïté sur la clé.

En 0.3.0, le résumé décrivait la clé *de vérification*, pas le fichier : un audit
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
    assert "file signed with HMAC-SHA256, verified with key" in report.summary()
    assert report.to_dict()["file_mode"] == "hmac-sha256"


def test_signed_file_without_key_is_not_called_tampered(tmp_path, monkeypatch):
    monkeypatch.delenv("PETRI_AUDIT_KEY", raising=False)
    path = tmp_path / "audit.jsonl"
    _write_audit(path, audit_key=KEY)
    code, text = _cli("audit-verify", path)
    assert code == 1  # toujours un échec : rien n'est authentifié
    first = text.splitlines()[0]
    assert "NOT AUTHENTICATED (key missing)" in first and "ALTERED" not in first
    assert "signatures NOT verified (no key given)" in first
    assert "SHA-256 (sans clé)" not in text and "chaînage SHA-256 sans clé" not in text
    assert "PETRI_AUDIT_KEY" in text


def test_plain_file_says_verified_without_key(tmp_path, monkeypatch):
    monkeypatch.delenv("PETRI_AUDIT_KEY", raising=False)
    path = tmp_path / "audit.jsonl"
    _write_audit(path)
    report = _api()(path)
    assert report.ok and report.file_mode == "sha256"
    assert "file chained with SHA-256 without signature, verified without key" in report.summary()


def test_plain_file_with_a_key_is_a_downgrade(tmp_path):
    path = tmp_path / "audit.jsonl"
    _write_audit(path)
    report = _api()(path, key=KEY)
    assert not report.ok
    first = report.summary().splitlines()[0]
    assert "ALTERED OR INVALID" in first and "although a key is given" in first
