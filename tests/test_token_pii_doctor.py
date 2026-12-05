"""TP-7: ``doctor`` knows ``token-pii``: its extra, its pins (revision and sha256), its load.

0.6.0 treated every ``type:`` detector as ``gliner-entities`` (``[gliner]`` extra, message
"gliner-entities model loaded").
"""

from __future__ import annotations

import pytest
import yaml

import token_pii_fakes as fakes
from helpers import base_config
from petri_decide import SupplyChainWarning, doctor
from petri_decide.doctor import EXTRAS, diagnose
from petri_decide.routing import gliner
from petri_decide.routing.token_pii import DEFAULT_REVISION, DEFAULT_SHA256


@pytest.fixture(autouse=True)
def _fresh_cache():
    gliner.clear_shared_models()
    yield
    gliner.clear_shared_models()


@pytest.fixture
def seen(monkeypatch, tmp_path):
    seen: dict = {"hub": tmp_path / "hub"}
    fakes.install(monkeypatch, seen)
    monkeypatch.setitem(
        DEFAULT_SHA256,
        "onnx",
        fakes.write_model(tmp_path / "hub" / "int8", model_file="model_int8.onnx"),
    )
    return seen


def workflow(tmp_path, options=None):
    config = base_config()
    config["detectors"] = {
        "pii_tok": {"type": "token-pii", **({"options": options} if options else {})}
    }
    config["routing"]["detectors"] = ["pii", "pii_tok"]
    path = tmp_path / "w.yaml"
    path.write_text(yaml.safe_dump(config, allow_unicode=True), encoding="utf-8")
    return path


def checks(report, name):
    return [(c.status, c.message) for c in report.checks if c.name == name]


def test_extras_are_listed():
    assert EXTRAS["token-pii"][0] == ("onnxruntime", "tokenizers", "numpy", "huggingface_hub")
    assert EXTRAS["token-pii-torch"][0] == ("transformers", "torch", "huggingface_hub")


def test_default_detector_is_reported_pinned_and_loaded_on_demand(seen, tmp_path, monkeypatch):
    monkeypatch.setattr(doctor, "_missing_modules", lambda extra: [])
    path = workflow(tmp_path)
    report = diagnose(path)
    info = checks(report, "detector pii_tok")
    assert info[0][0] == "info" and info[0][1].startswith(
        "token-pii (Wismut/nym-pii-multilingual, backend onnx)"
    )
    supply = [m for s, m in checks(report, "supply chain") if "pii_tok" in m]
    assert f"detector pii_tok: Wismut/nym-pii-multilingual pinned at {DEFAULT_REVISION}" in supply
    assert "detector pii_tok: 3 file(s) pinned by sha256" in supply
    assert "sessions" not in seen  # not loaded without --load-models
    loaded = diagnose(path, load_models=True)
    assert ("ok", "token-pii model loaded") in checks(loaded, "detector pii_tok")
    assert seen["sessions"]


def test_the_backend_decides_the_required_extra(seen, tmp_path, monkeypatch):
    monkeypatch.setattr(
        doctor, "_missing_modules", lambda extra: ["torch"] if extra == "token-pii-torch" else []
    )
    report = diagnose(workflow(tmp_path, {"backend": "transformers"}))
    assert checks(report, "extra token-pii-torch")[0][0] == "error"
    assert checks(report, "extra token-pii")[0][0] == "ok"
    assert ("error", "not built: missing extra(s), see above") in checks(report, "orchestrator")


def test_unpinned_custom_model_without_sha256(seen, tmp_path, monkeypatch):
    monkeypatch.setattr(doctor, "_missing_modules", lambda extra: [])
    with pytest.warns(SupplyChainWarning, match="org/pii without revision"):  # orchestrator built
        report = diagnose(
            workflow(tmp_path, {"model": "org/pii", "labels": {"GIVEN_NAME": "personne"}})
        )
    supply = checks(report, "supply chain")
    assert any(
        s == "warn" and "detector pii_tok: model org/pii without revision" in m for s, m in supply
    )
    assert (
        "info",
        "detector pii_tok: model files without sha256 check; pin them: sha256: {file: <sha256sum>}",
    ) in supply
