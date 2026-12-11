"""0.8.1, external audit of 0.8.0, point 4: ``token-pii`` model shadowed from the cwd.

``TokenPiiDetector`` resolved ``model`` with ``Path(model).is_dir()``, from the current
directory: a folder ``./org/model`` replaced the Hub repository ``org/model`` silently,
without warning, also in strict mode (the unpinned-model check looked in the cwd too).
The 0.8.0 contract S8-2 of ``strands-decider`` now applies:

* a Hub id ``org/model`` is never shadowed by a directory of the current directory;
* from a configuration, a relative ``model`` is resolved from the configuration folder;
* a path written explicitly (``./``, ``../``, ``~``, absolute, ``\\``) that is not a
  directory is a ``ConfigError``, never a Hub download of the same name;
* strict mode stays strict.
"""

from __future__ import annotations

import pytest
import yaml

import token_pii_fakes as fakes
from helpers import FixedRouter, base_config
from petri_decide import ConfigError, Orchestrator
from petri_decide.routing import gliner
from petri_decide.routing.token_pii import TokenPiiDetector

COMMIT = "b" * 40
LABELS = {"GIVEN_NAME": "personne", "SURNAME": "personne"}


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.delenv("PETRI_DECIDE_STRICT_SUPPLY_CHAIN", raising=False)
    gliner.clear_shared_models()
    yield
    gliner.clear_shared_models()


@pytest.fixture
def seen(monkeypatch, tmp_path):
    seen: dict = {"hub": tmp_path / "hub"}
    fakes.install(monkeypatch, seen)
    fakes.write_model(tmp_path / "hub")
    return seen


def _sessions(seen) -> list[str]:
    return [name for name, _, _ in seen.get("sessions", [])]


def test_a_cwd_directory_named_like_the_repository_does_not_shadow_the_hub(
    seen, tmp_path, monkeypatch
):
    fakes.write_model(tmp_path / "cwd" / "org" / "model", model_file="model.onnx")
    monkeypatch.chdir(tmp_path / "cwd")
    detector = TokenPiiDetector(model="org/model", revision=COMMIT, labels=LABELS)
    assert detector("je suis Jean Dupont") is True
    assert [d[0] for d in seen["downloads"]] == ["org/model"] * 3  # from the Hub
    assert detector.local_directory is None


def test_strict_mode_stays_strict_with_a_cwd_directory(seen, tmp_path, monkeypatch):
    fakes.write_model(tmp_path / "cwd" / "org" / "model")
    monkeypatch.chdir(tmp_path / "cwd")
    monkeypatch.setenv("PETRI_DECIDE_STRICT_SUPPLY_CHAIN", "1")
    with pytest.raises(ConfigError, match="without revision"):
        TokenPiiDetector(model="org/model", labels=LABELS)
    monkeypatch.delenv("PETRI_DECIDE_STRICT_SUPPLY_CHAIN")
    detector = TokenPiiDetector(model="org/model", labels=LABELS)
    assert detector.supply_chain_warning and "without revision" in detector.supply_chain_warning


@pytest.mark.parametrize("model", ["./missing", "../missing", "/nonexistent/token-pii-model"])
def test_an_explicit_path_that_does_not_exist_is_an_error(seen, model):
    with pytest.raises(ConfigError, match="local directory not found"):
        TokenPiiDetector(model=model, labels=LABELS)
    assert "downloads" not in seen


def test_an_explicit_relative_path_is_read_from_the_cwd_in_python(seen, tmp_path, monkeypatch):
    fakes.write_model(tmp_path / "cwd" / "org" / "model")
    monkeypatch.chdir(tmp_path / "cwd")
    detector = TokenPiiDetector(model="./org/model", labels=LABELS)
    assert detector.local_directory == (tmp_path / "cwd" / "org" / "model").resolve()
    assert detector("je suis Jean Dupont") is True
    assert "downloads" not in seen


def _write(tmp_path, model: str):
    cfg = base_config()
    cfg["detectors"] = {
        "pii_tok": {"type": "token-pii", "options": {"model": model, "labels": LABELS}}
    }
    cfg["routing"]["detectors"] = ["pii", "pii_tok"]
    path = tmp_path / "proj" / "w.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(cfg, allow_unicode=True), encoding="utf-8")
    return path


@pytest.mark.parametrize("model", ["models/tp", "./models/tp"])
def test_a_relative_model_is_resolved_from_the_configuration_folder(
    seen, tmp_path, monkeypatch, model
):
    directory = tmp_path / "proj" / "models" / "tp"
    fakes.write_model(directory)
    path = _write(tmp_path, model)
    # The same relative path in the cwd holds another model: it must not be read.
    fakes.write_model(tmp_path / "elsewhere" / "models" / "tp", model_file="model.onnx")
    monkeypatch.chdir(tmp_path / "elsewhere")
    orchestrator = Orchestrator(
        path, router=FixedRouter({"auto": 0.9, "manuel": 0.1}), require_verified=False
    )
    detector = orchestrator.gates["tri"].detectors["pii_tok"]
    assert detector.local_directory == directory.resolve()
    assert "downloads" not in seen


def test_an_explicit_missing_path_in_a_configuration_is_an_error(seen, tmp_path):
    path = _write(tmp_path, "./models/missing")
    with pytest.raises(ConfigError, match="local directory not found"):
        Orchestrator(path, router=FixedRouter({"auto": 0.9, "manuel": 0.1}), require_verified=False)
    assert "downloads" not in seen
