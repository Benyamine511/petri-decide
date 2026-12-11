"""TP-3: ``token-pii`` errors are clear ConfigErrors (missing extra, sha256, model format).

Same supply-chain behaviour as the ``gliner-onnx`` router and ``gliner-entities``: pinned
digests are checked before anything is loaded, an unpinned Hub model emits a
SupplyChainWarning, which is a ConfigError in strict mode.
"""

from __future__ import annotations

import json
import sys

import pytest

import token_pii_fakes as fakes
from petri_decide import ConfigError, SupplyChainWarning
from petri_decide.routing import gliner
from petri_decide.routing.token_pii import TokenPiiDetector

LABELS = {"GIVEN_NAME": "personne"}


@pytest.fixture(autouse=True)
def _fresh_cache():
    gliner.clear_shared_models()
    yield
    gliner.clear_shared_models()


@pytest.fixture
def seen(monkeypatch, tmp_path):
    seen: dict = {"hub": tmp_path / "hub"}
    fakes.install(monkeypatch, seen)
    return seen


@pytest.fixture
def local(tmp_path):
    digests = fakes.write_model(tmp_path / "local")
    return str(tmp_path / "local"), digests


@pytest.mark.parametrize(
    ("module", "backend", "extra"),
    [
        ("onnxruntime", "onnx", r"petri-decide\[token-pii\]"),
        ("tokenizers", "onnx", r"petri-decide\[token-pii\]"),
        ("numpy", "onnx", r"petri-decide\[token-pii\]"),
        ("huggingface_hub", "onnx", r"petri-decide\[token-pii\]"),
        ("transformers", "transformers", r"petri-decide\[token-pii-torch\]"),
        ("torch", "transformers", r"petri-decide\[token-pii-torch\]"),
    ],
)
def test_missing_extra_is_reported_at_construction(seen, monkeypatch, module, backend, extra):
    monkeypatch.setitem(sys.modules, "transformers", object())
    monkeypatch.setitem(sys.modules, "torch", object())
    monkeypatch.setitem(sys.modules, module, None)
    with pytest.raises(
        ConfigError, match=rf"detectors\.pii .*module '{module}' not found.*{extra}"
    ):
        TokenPiiDetector(name="pii", backend=backend)


def test_a_local_model_does_not_need_huggingface_hub(seen, local, monkeypatch):
    monkeypatch.setitem(sys.modules, "huggingface_hub", None)
    assert TokenPiiDetector(model=local[0], labels=LABELS)("je suis Jean Dupont") is True


def test_wrong_sha256_is_refused_before_loading(seen, local):
    path, digests = local
    detector = TokenPiiDetector(model=path, labels=LABELS, sha256={"model.onnx": "0" * 64})
    with pytest.raises(
        ConfigError, match=r"token-pii\.sha256: model\.onnx does not match its sha256"
    ):
        detector.load()
    assert "sessions" not in seen and "tokenizers" not in seen  # nothing was loaded
    good = TokenPiiDetector(model=path, labels=LABELS, sha256=digests)
    assert good.load().loaded


def test_default_digests_are_checked(seen, tmp_path):
    fakes.write_model(tmp_path / "hub" / "int8", model_file="model_int8.onnx")  # not the real files
    with pytest.raises(ConfigError, match="does not match its sha256"):
        TokenPiiDetector()("je suis Jean Dupont")


def test_a_cached_model_is_not_reused_for_other_digests(seen, local):
    path, digests = local
    TokenPiiDetector(model=path, labels=LABELS, sha256=digests).load()
    with pytest.raises(ConfigError, match="does not match its sha256"):
        TokenPiiDetector(model=path, labels=LABELS, sha256={"model.onnx": "1" * 64}).load()


def test_a_gliner_v1_model_gets_a_clear_message(seen, tmp_path):
    directory = tmp_path / "gliner-v1"
    directory.mkdir()
    (directory / "gliner_config.json").write_text("{}", encoding="utf-8")
    (directory / "pytorch_model.bin").write_bytes(b"x")
    with pytest.raises(
        ConfigError,
        match=r"config\.json, tokenizer\.json, model\.onnx not found.*GLiNER \(v1\) model",
    ):
        TokenPiiDetector(model=str(directory), labels=LABELS).load()


@pytest.mark.parametrize(
    "config",
    [
        {"architectures": ["BertModel"], "id2label": {"0": "O", "1": "B-GIVEN_NAME"}},
        {
            "architectures": ["BertForTokenClassification"],
            "id2label": {"0": "LABEL_0", "1": "LABEL_1"},
        },
        {"architectures": ["BertForTokenClassification"]},
        ["not", "a", "mapping"],
    ],
)
def test_a_model_that_is_not_token_classification_is_refused(seen, tmp_path, config):
    fakes.write_model(tmp_path / "m", config=config)
    with pytest.raises(ConfigError, match="is not a token-classification model"):
        TokenPiiDetector(model=str(tmp_path / "m"), labels=LABELS).load()


def test_an_unreadable_config_is_refused(seen, tmp_path):
    fakes.write_model(tmp_path / "m")
    (tmp_path / "m" / "config.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(ConfigError, match="unreadable config.json"):
        TokenPiiDetector(model=str(tmp_path / "m"), labels=LABELS).load()


def test_labels_unknown_to_the_model_are_refused(seen, local):
    detector = TokenPiiDetector(
        model=local[0], labels={"NAME": "personne", "GIVEN_NAME": "personne"}
    )
    with pytest.raises(ConfigError, match=r"options\.labels: \['NAME'\] not produced by the model"):
        detector.load()


def test_hub_failure_unpinned_warning_and_strict_mode(seen, monkeypatch):
    with pytest.warns(SupplyChainWarning, match="org/other without revision"):
        detector = TokenPiiDetector(model="org/other", labels=LABELS)
    assert "without revision" in str(detector.supply_chain_warning)
    with pytest.raises(
        ConfigError,
        match=r"cannot get config\.json from org/other at revision None: FileNotFoundError: 404",
    ):
        detector.load()
    monkeypatch.setenv("PETRI_DECIDE_STRICT_SUPPLY_CHAIN", "1")
    with pytest.raises(ConfigError, match="strict mode"):
        TokenPiiDetector(model="org/other", labels=LABELS)
    pinned = TokenPiiDetector(model="org/other", labels=LABELS, revision="a" * 40)
    assert pinned.supply_chain_warning is None


def test_hub_files_in_a_subfolder(seen, tmp_path):
    fakes.write_model(tmp_path / "hub" / "onnx", model_file="m.onnx")
    detector = TokenPiiDetector(
        model="org/x", revision="b" * 40, labels=LABELS, subfolder="onnx", model_file="m.onnx"
    )
    assert detector("je suis Jean Dupont") is True
    assert {f for _, f, _ in seen["downloads"]} == {
        "onnx/m.onnx",
        "onnx/tokenizer.json",
        "onnx/config.json",
    }
    assert (
        json.loads((tmp_path / "hub" / "onnx" / "config.json").read_text())["id2label"]["0"] == "O"
    )
