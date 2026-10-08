"""Phase 4 (A3) : ``petri-decide doctor``, diagnostic sans réseau ni requête LLM.

Avant 0.4 : aucune commande de diagnostic ; une variable de clé absente, un extra
manquant ou un export GLiNER incomplet n'apparaissaient qu'au premier run.
"""

from __future__ import annotations

import json

import pytest
import yaml

from helpers import TEMPLATE, base_config, fan_config
from petri_decide import doctor
from petri_decide.doctor import diagnose, render
from test_cli import call

FAKE_KEY = "valeur-secrete-de-test-0123456789"


@pytest.fixture(autouse=True)
def _no_audit_key(monkeypatch):
    monkeypatch.delenv("PETRI_AUDIT_KEY", raising=False)
    monkeypatch.delenv("DOCTOR_TEST_KEY", raising=False)


def _status(report, name):
    return [c.status for c in report.checks if c.name == name]


def _llm_config(tmp_path, **executor):
    cfg = base_config()
    cfg["humans"] = {"default": {"type": "reject_all"}}
    cfg["executors"] = {"worker": {"type": "openai", "model": "m", **executor}}
    path = tmp_path / "w.yaml"
    path.write_text(yaml.safe_dump(cfg), encoding="utf-8")
    return path


def test_without_config_checks_python_extras_and_audit_key():
    report = diagnose()
    assert _status(report, "python") == ["ok"]
    assert {c.name for c in report.checks} >= {f"extra {e}" for e in doctor.EXTRAS}
    assert _status(report, "clé d'audit") == ["warn"]
    assert report.ok


def test_audit_key_present_or_too_short(monkeypatch):
    monkeypatch.setenv("PETRI_AUDIT_KEY", FAKE_KEY)
    report = diagnose()
    assert _status(report, "clé d'audit") == ["ok"]
    assert FAKE_KEY not in json.dumps(report.to_dict())
    monkeypatch.setenv("PETRI_AUDIT_KEY", "court")
    assert _status(diagnose(), "clé d'audit") == ["error"]


def test_template_is_ready():
    report = diagnose(TEMPLATE)
    assert report.ok and _status(report, "workflow") == ["ok"]
    assert _status(report, "vérification")[0] == "ok"
    assert _status(report, "exemples de contrôle") == ["ok"]


def test_missing_key_variable_is_an_error_without_showing_values(tmp_path, monkeypatch):
    config = _llm_config(
        tmp_path, base_url="https://api.example.com/v1", api_key_env="DOCTOR_TEST_KEY"
    )
    report = diagnose(config)
    assert not report.ok and _status(report, "exécutant worker") == ["error"]
    assert any("variable DOCTOR_TEST_KEY absente" in line for line in render(report))
    monkeypatch.setenv("DOCTOR_TEST_KEY", FAKE_KEY)
    report = diagnose(config)
    assert report.ok and _status(report, "exécutant worker") == ["ok"]
    assert FAKE_KEY not in "\n".join(render(report))


def test_remote_server_without_key_warns_local_server_is_fine(tmp_path):
    remote = diagnose(_llm_config(tmp_path, base_url="https://api.example.com/v1"))
    assert _status(remote, "exécutant worker") == ["warn"]
    local = diagnose(_llm_config(tmp_path, base_url="http://localhost:11434/v1"))
    assert _status(local, "exécutant worker") == ["ok"]


def test_broken_config_is_an_error(tmp_path):
    path = tmp_path / "w.yaml"
    path.write_text("net: {places: []}\n", encoding="utf-8")
    report = diagnose(path)
    assert not report.ok and _status(report, "workflow") == ["error"]


def test_missing_extra_required_by_the_workflow(tmp_path, monkeypatch):
    cfg = base_config()
    cfg["humans"] = {"default": {"type": "reject_all"}}
    cfg["executors"] = {"worker": {"type": "pydantic-ai", "model": "test"}}
    path = tmp_path / "w.yaml"
    path.write_text(yaml.safe_dump(cfg), encoding="utf-8")
    real = doctor._installed
    monkeypatch.setattr(doctor, "_installed", lambda m: m != "pydantic_ai" and real(m))
    report = diagnose(path)
    assert _status(report, "extra pydantic-ai") == ["error"]
    assert _status(report, "orchestrateur") == ["error"]
    assert not report.ok


def test_failed_verification_is_an_error(tmp_path):
    config = fan_config()
    for name in ("run_a", "run_b"):
        config["net"]["transitions"][name]["store"] = "cle"
    net = config["net"]
    net["places"].append("relay")
    net["transitions"]["split"]["post"] = {"a_in": 1, "relay": 1}
    net["transitions"] = {
        "relay_b": {"pre": {"relay": 1}, "post": {"b_in": 1}},
        **net["transitions"],
    }
    config["executors"] = {"ea": {"type": "echo"}, "eb": {"type": "echo"}}
    path = tmp_path / "w.yaml"
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    report = diagnose(path)
    failed = [c for c in report.checks if c.name == "vérification" and c.status == "error"]
    assert failed and "store_conflict" in failed[0].message and not report.ok


def test_gliner_onnx_export(tmp_path):
    pytest.importorskip("onnxruntime")
    pytest.importorskip("tokenizers")
    export = tmp_path / "export"
    export.mkdir()
    for name in ("model.onnx", "tokenizer.json", "gliner_onnx.py"):
        (export / name).write_text("", encoding="utf-8")
    (export / "gliner_onnx.py").write_text(
        "class Task:\n    def __init__(self, *a):\n        pass\n\n\n"
        "class GlinerOnnx:\n    def __init__(self, *a, **k):\n"
        "        raise RuntimeError('modèle illisible')\n",
        encoding="utf-8",
    )
    cfg = yaml.safe_load(TEMPLATE.read_text(encoding="utf-8"))
    for point in cfg["routing"] if isinstance(cfg["routing"], list) else [cfg["routing"]]:
        point["router"] = {"type": "gliner-onnx", "export_dir": str(export)}
    path = tmp_path / "w.yaml"
    path.write_text(yaml.safe_dump(cfg, allow_unicode=True), encoding="utf-8")
    report = diagnose(path)
    routers = [c for c in report.checks if c.name.startswith("routeur")]
    assert routers and routers[0].status == "ok" and "export ONNX complet" in routers[0].message
    loaded = diagnose(path, load_models=True)
    routers = [c for c in loaded.checks if c.name.startswith("routeur")]
    assert routers[0].status == "error" and "modèle illisible" in routers[0].message


def test_hf_cache_detection(tmp_path, monkeypatch):
    pytest.importorskip("huggingface_hub")
    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path / "vide"))
    assert doctor._hf_cached(str(tmp_path)) is True  # chemin local
    assert doctor._hf_cached("org/modele-absent") is False


def test_cli_text_and_json(tmp_path):
    code, out, _ = call("doctor", TEMPLATE)
    assert code == 0 and out.splitlines()[0].startswith("petri-decide ")
    assert "✓ workflow" in out and out.rstrip().endswith("prêt")
    code, out, _ = call(
        "doctor",
        "--json",
        _llm_config(tmp_path, base_url="https://api.example.com/v1", api_key_env="DOCTOR_TEST_KEY"),
    )
    payload = json.loads(out)
    assert code == 1 and payload["ok"] is False and payload["errors"] >= 1
    assert {"name", "status", "message"} <= set(payload["checks"][0])
