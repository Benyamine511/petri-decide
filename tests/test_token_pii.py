"""TP-2: built-in ``token-pii`` detector (0.7.0): pii rules OR a token-classification model.

Defaults = the fr-search study (Wismut/nym-pii-multilingual, INT8 ONNX, threshold 0.5,
min_person_words 1, only persons raise the flag): recall 312/360 (86.7 %), 1/265 false
alarm on the SecOps clean messages. All tests here use fakes (tests/token_pii_fakes.py).
"""

from __future__ import annotations

import pytest

import token_pii_fakes as fakes
from helpers import FixedRouter, base_config
from petri_decide import ConfigError, Orchestrator, load_config
from petri_decide.routing import gliner, token_pii
from petri_decide.routing.token_pii import (
    DEFAULT_LABELS,
    DEFAULT_MODEL,
    DEFAULT_REVISION,
    DEFAULT_SHA256,
    TokenEntity,
    TokenPiiDetector,
    build_token_pii_detector,
)

NAME = "je suis Jean Dupont"
FIRST = "appelle john ce soir"  # john: score 0.6
EMAIL = "écrivez à jean.dupont@example.com"
CLEAN = "quel temps fera-t-il demain"


@pytest.fixture(autouse=True)
def _fresh_cache():
    gliner.clear_shared_models()
    yield
    gliner.clear_shared_models()


@pytest.fixture
def seen(monkeypatch, tmp_path):
    seen: dict = {"hub": tmp_path / "hub"}
    fakes.install(monkeypatch, seen)
    digests = fakes.write_model(tmp_path / "hub" / "int8", model_file="model_int8.onnx")
    monkeypatch.setitem(DEFAULT_SHA256, "onnx", digests)  # the fake files stand for the real ones
    return seen


@pytest.fixture
def local(tmp_path):
    """A custom model in a local directory."""
    fakes.write_model(tmp_path / "local")
    return str(tmp_path / "local")


def test_defaults_are_the_study_ones(seen):
    detector = TokenPiiDetector()
    assert (detector.model, detector.revision, detector.backend) == (
        DEFAULT_MODEL,
        DEFAULT_REVISION,
        "onnx",
    )
    assert DEFAULT_MODEL == "Wismut/nym-pii-multilingual"
    assert DEFAULT_REVISION == "0ed0242d67a30ca6a83e5f118506ff1e1daf83ca"
    assert (detector.subfolder, detector.model_file) == ("int8", "model_int8.onnx")
    assert detector.threshold == 0.5 and detector.min_person_words == 1
    assert detector.flag == ("personne",) and detector.person_label == "personne"
    assert detector.labels == dict(DEFAULT_LABELS) and detector.sha256 == DEFAULT_SHA256["onnx"]
    assert detector.supply_chain_warning is None  # pinned revision and digests
    assert not detector.loaded
    described = detector.describe()
    assert described["type"] == "token-pii" and described["flag"] == ["personne"]
    assert (
        described["revision"] == DEFAULT_REVISION and described["sha256"] == DEFAULT_SHA256["onnx"]
    )


def test_default_labels_map_the_model_types_to_our_categories():
    assert DEFAULT_LABELS["GIVEN_NAME"] == DEFAULT_LABELS["SURNAME"] == "personne"
    assert DEFAULT_LABELS["IBAN"] == "iban" and DEFAULT_LABELS["SSN"] == "numero_securite_sociale"
    assert (
        DEFAULT_LABELS["STREET_ADDRESS"] == "adresse"
        and DEFAULT_LABELS["PASSPORT"] == "numero_identite"
    )
    assert (
        "CITY" not in DEFAULT_LABELS and "DATE" not in DEFAULT_LABELS
    )  # not personal on their own
    assert set(DEFAULT_LABELS) <= set(fakes.TYPES)


def test_rules_first_then_the_model_downloaded_at_the_pinned_revision(seen):
    detector = TokenPiiDetector()
    assert detector(EMAIL) is True
    assert "downloads" not in seen and not detector.loaded  # rules matched: no model pass
    assert detector(NAME) is True
    assert {f for _, f, _ in seen["downloads"]} == {
        "int8/config.json",
        "int8/tokenizer.json",
        "int8/model_int8.onnx",
    }
    assert {(r, v) for r, _, v in seen["downloads"]} == {(DEFAULT_MODEL, DEFAULT_REVISION)}
    assert seen["sessions"] == [("model_int8.onnx", 0, ["CPUExecutionProvider"])]
    assert seen["no_truncation"] and seen["no_padding"]
    assert seen["feeds"][-1] == ["attention_mask", "input_ids"]
    assert detector(CLEAN) is False
    assert detector("rendez-vous à Paris") is False  # CITY is not mapped
    found = detector.entities_found(NAME)
    assert [(c, t) for c, t, _ in found] == [("personne", "Jean"), ("personne", "Dupont")]
    assert round(found[0][2], 6) == 0.99


def test_the_model_reads_the_normalized_text(seen):
    detector = TokenPiiDetector()
    assert detector("je suis Ｊｅａｎ Dupont") is True
    assert seen["encoded"][-1] == NAME


def test_threshold_and_min_person_words(seen):
    assert TokenPiiDetector()(FIRST) is True  # 0.6 >= 0.5, one word is enough (mpw 1)
    assert TokenPiiDetector(threshold=0.7)(FIRST) is False
    two = TokenPiiDetector(min_person_words=2)
    assert two(FIRST) is False
    assert two(NAME) is True  # first name and surname spans: their words add up


def test_flag_selects_the_categories_and_entities_lists_everything(seen):
    invoice = "facture FA-2025-846493 à Paris"
    assert TokenPiiDetector()(invoice) is False  # ACCOUNT_NUMBER → iban, not flagged by default
    assert TokenPiiDetector(flag=["personne", "iban"])(invoice) is True
    entities = [e._replace(score=round(e.score, 6)) for e in TokenPiiDetector().entities(invoice)]
    assert entities == [
        TokenEntity("ACCOUNT_NUMBER", "iban", "FA-2025-846493", 8, 22, 0.99),
        TokenEntity("CITY", None, "Paris", 25, 30, 0.99),
    ]


def test_person_label_none_disables_the_word_filter(seen):
    assert TokenPiiDetector(min_person_words=3, person_label=None)(FIRST) is True


def test_custom_model_in_a_local_directory_needs_its_labels(seen, local):
    with pytest.raises(ConfigError, match="labels: required"):
        TokenPiiDetector(model=local)
    detector = TokenPiiDetector(model=local, labels={"GIVEN_NAME": "personne"}, threads=2)
    assert (detector.subfolder, detector.model_file, detector.sha256) == ("", "model.onnx", {})
    assert detector.supply_chain_warning is None  # local directory
    assert detector(NAME) is True and detector(FIRST) is True
    assert "downloads" not in seen
    assert seen["sessions"] == [("model.onnx", 2, ["CPUExecutionProvider"])]


def test_models_are_shared_and_loaded_once(seen):
    first, second = TokenPiiDetector(), TokenPiiDetector(threshold=0.9)
    first.load()
    second(NAME)
    assert len(seen["sessions"]) == 1 and second.loaded
    TokenPiiDetector(shared=False).load()
    assert len(seen["sessions"]) == 2


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({"backend": "tf"}, "backend: 'onnx' or 'transformers' expected"),
        ({"threshold": 0}, "threshold"),
        ({"threshold": 1.5}, "threshold"),
        ({"threshold": True}, "threshold"),
        ({"min_person_words": 0}, "min_person_words"),
        ({"threads": 0}, "threads"),
        ({"flag": []}, "flag: non-empty list"),
        ({"flag": "personne"}, "flag: non-empty list"),
        ({"flag": ["inconnu"]}, "flag: 'inconnu' is not a category of labels"),
        ({"labels": {}}, "labels: non-empty mapping"),
        ({"labels": {"X": 3}}, "labels.X: category text expected"),
        ({"labels": {"": "personne"}}, "labels: model labels are non-empty texts"),
        ({"labels": {"B-GIVEN_NAME": "personne"}}, "without its B-/I- prefix"),
        ({"person_label": "nom"}, "person_label: 'nom' is not a category of labels"),
        ({"sha256": {"model_int8.onnx": "zz"}}, "64 hexadecimal"),
        ({"sha256": {"other.bin": "a" * 64}}, "unknown file"),
        ({"revision": "bad rev!"}, "revision"),
        ({"model": ""}, "model: non-empty text"),
        ({"subfolder": "../x"}, "subfolder: relative path without '..'"),
        ({"subfolder": "/abs"}, "subfolder: relative path without '..'"),
        ({"model_file": "a/model.onnx"}, "model_file: file name expected"),
        ({"model_file": "model.bin"}, "model_file: .onnx file expected"),
        ({"backend": "transformers", "model_file": "model.onnx"}, "model_file: onnx backend only"),
        ({"colour": "red"}, "unknown key"),
    ],
)
def test_invalid_options_are_refused_without_loading(seen, options, message):
    with pytest.raises(ConfigError, match=message):
        build_token_pii_detector("pii", options)
    assert "sessions" not in seen and "downloads" not in seen


def test_error_messages_name_the_detector(seen):
    with pytest.raises(ConfigError, match=r"detectors\.pii_tok\.options\.threshold"):
        build_token_pii_detector("pii_tok", {"threshold": 2})
    with pytest.raises(ConfigError, match=r"^token-pii\.options\.threshold"):
        TokenPiiDetector(threshold=2)


# -- configuration -------------------------------------------------------------------------


def config_with(spec, name="pii_tok", detectors=None):
    config = base_config()
    config["detectors"] = {name: spec}
    config["routing"]["detectors"] = detectors or ["pii", name]
    return config


def test_yaml_declaration_is_checked_at_load_time():
    loaded = load_config(config_with({"type": "token-pii", "options": {"threshold": 0.6}}))
    assert loaded.detectors["pii_tok"]["type"] == "token-pii"
    assert dict(loaded.detectors["pii_tok"]["options"]) == {"threshold": 0.6}
    with pytest.raises(ConfigError, match=r"detectors\.pii_tok\.options\.threshold"):
        load_config(config_with({"type": "token-pii", "options": {"threshold": 0}}))
    with pytest.raises(ConfigError, match="built-in types: gliner-entities, token-pii"):
        load_config(config_with({"type": "regex"}))


def test_orchestrator_uses_it_and_can_replace_the_builtin_pii(seen):
    config = config_with({"type": "token-pii"}, name="pii", detectors=["pii"])
    orchestrator = Orchestrator(
        config, router=FixedRouter({"auto": 0.9, "manuel": 0.1}), require_verified=False
    )
    assert isinstance(orchestrator.gates["tri"].detectors["pii"], TokenPiiDetector)
    assert orchestrator.decide(NAME).flags == ("pii",)
    assert orchestrator.decide(EMAIL).flags == ("pii",)  # the rules still run
    assert orchestrator.decide(CLEAN).flags == ()


def test_module_constants():
    assert token_pii.DETECTOR_TYPE == "token-pii"
    assert token_pii.DEFAULT_THRESHOLD == 0.5 and token_pii.DEFAULT_MIN_PERSON_WORDS == 1
    assert token_pii.DEFAULT_FLAG == ("personne",)
