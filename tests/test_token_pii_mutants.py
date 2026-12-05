"""TP-13: tests written from the survivors of the targeted mutation run on token_pii.py
(mutmut 3.9.0, 947 mutants, 114 survivors at 5cc3649): exact windows, provenance, order,
threshold boundary, error prefixes, path checks, the shared-model key, the ONNX feeds."""

from __future__ import annotations

import itertools
import re

import pytest

import token_pii_fakes as fakes
from petri_decide import ConfigError
from petri_decide.routing import gliner
from petri_decide.routing.token_pii import (
    WINDOW_CHARS,
    WINDOW_OVERLAP,
    TokenPiiDetector,
    _windows,
    build_token_pii_detector,
    check_options,
    resolved_options,
)

LABELS = {"GIVEN_NAME": "personne", "SURNAME": "personne", "CITY": "ville"}
SHA = "a" * 40
OTHER = "b" * 40


@pytest.fixture(autouse=True)
def _fresh_cache():
    gliner.clear_shared_models()
    yield
    gliner.clear_shared_models()


@pytest.fixture
def seen(monkeypatch, tmp_path):
    seen: dict = {"hub": tmp_path / "hub"}
    fakes.install(monkeypatch, seen)
    fakes.write_model(tmp_path / "hub")
    fakes.write_model(tmp_path / "local")
    seen["local"] = str(tmp_path / "local")
    return seen


# --- windows -------------------------------------------------------------------------


def _check_windows(text: str) -> list[tuple[int, int]]:
    windows = _windows(text)
    assert windows[0][0] == 0 and windows[-1][1] == len(text)
    for (start, end), (following, _) in itertools.pairwise(windows):
        assert start + WINDOW_CHARS < len(text)  # only the window reaching the end is short
        assert end - start <= WINDOW_CHARS
        second_half = text[start + WINDOW_CHARS // 2 : start + WINDOW_CHARS]
        if any(c.isspace() for c in second_half):
            # cut at the LAST space of the second half
            assert text[end].isspace()
            assert not any(c.isspace() for c in text[end + 1 : start + WINDOW_CHARS])
        else:
            assert end == start + WINDOW_CHARS
        overlap = text[end - WINDOW_OVERLAP : end]
        if any(c.isspace() for c in overlap):
            # the next window starts after the FIRST space of the overlap
            assert text[following - 1].isspace()
            assert not any(c.isspace() for c in text[end - WINDOW_OVERLAP : following - 1])
        else:
            assert following == end - WINDOW_OVERLAP
    return windows


@pytest.mark.parametrize(
    "text",
    [
        "mot " * 1500,
        "un\tdeux\ntrois " * 700,
        "a" * 1500 + " " + "b" * 3000,
        "a" * 800 + " " + "b" * 4000,
        "x" * 4500,
        ("abcdefghij " * 30 + "z" * 700) * 6,
    ],
)
def test_windows_cut_at_the_last_space_and_restart_after_the_first(text):
    _check_windows(text)


def test_windows_exact_values():
    assert _windows("mot " * 500) == [(0, 2000)]  # exactly WINDOW_CHARS: one window
    assert _windows("a" * 1500 + " " + "b" * 3000) == [(0, 1500), (1300, 3300), (3100, 4501)]
    assert _windows("a" * 800 + " " + "b" * 4000) == [(0, 2000), (1800, 3800), (3600, 4801)]


# --- provenance, order, threshold -----------------------------------------------------


def test_describe_is_the_complete_provenance(seen):
    detector = TokenPiiDetector(
        model=seen["local"],
        labels=LABELS,
        threshold=0.7,
        min_person_words=2,
        flag=["personne", "ville"],
        sha256={},
    )
    assert detector.describe() == {
        "type": "token-pii",
        "model": seen["local"],
        "revision": None,
        "backend": "onnx",
        "subfolder": "",
        "model_file": "model.onnx",
        "sha256": {},
        "threshold": 0.7,
        "min_person_words": 2,
        "flag": ["personne", "ville"],
        "labels": LABELS,
        "person_label": "personne",
    }


def test_entities_are_in_text_order_and_the_threshold_is_inclusive(seen):
    detector = TokenPiiDetector(model=seen["local"], labels=LABELS, sha256={}, threshold=0.1)
    found = detector.entities("Jean habite Paris avec Victor")
    assert [(e.label, e.text) for e in found] == [
        ("GIVEN_NAME", "Jean"),
        ("CITY", "Paris"),
        ("GIVEN_NAME", "Victor"),
    ]
    score = detector.entities("appelle john")[0].score
    exact = TokenPiiDetector(model=seen["local"], labels=LABELS, sha256={}, threshold=score)
    assert [e.text for e in exact.entities("appelle john")] == ["john"]


def test_onnx_feeds_are_int64_and_only_logits_are_read(seen):
    detector = TokenPiiDetector(model=seen["local"], labels=LABELS, sha256={})
    assert detector("je suis Jean") is True
    assert seen["tokenizers"] == ["tokenizer.json"]
    assert seen["dtypes"] == ["int64", "int64"]
    assert seen["outputs"] == [["logits"]]
    assert seen["feed_values"][0]["attention_mask"] == [[1, 1, 1, 1, 1]]


def test_two_revisions_do_not_share_a_model(seen):
    first = TokenPiiDetector(model="org/pii", revision=SHA, labels=LABELS, sha256={})
    second = TokenPiiDetector(model="org/pii", revision=OTHER, labels=LABELS, sha256={})
    first.load()
    second.load()
    assert {revision for _, _, revision in seen["downloads"]} == {SHA, OTHER}


def test_a_hub_model_at_the_root_downloads_plain_file_names(seen):
    TokenPiiDetector(model="org/pii", revision=SHA, labels=LABELS, sha256={}).load()
    assert [f for _, f, _ in seen["downloads"]] == ["config.json", "tokenizer.json", "model.onnx"]


# --- options and errors -----------------------------------------------------------------


def test_threshold_one_and_boolean_word_counts():
    check_options("t", {"threshold": 1.0})
    with pytest.raises(ConfigError, match=r"^detectors\.t\.options\.min_person_words"):
        check_options("t", {"min_person_words": True})


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({"revision": 5}, r"^detectors\.pii_tok\.options\.revision"),
        ({"subfolder": 123}, r"^detectors\.pii_tok\.options\.subfolder"),
        ({"subfolder": "a\\b"}, r"^detectors\.pii_tok\.options\.subfolder"),
        ({"model_file": 123}, r"^detectors\.pii_tok\.options\.model_file"),
        ({"model_file": "a\\b.onnx"}, r"^detectors\.pii_tok\.options\.model_file"),
        ({"sha256": {"other.bin": "0" * 64}}, r"^detectors\.pii_tok\.options\.sha256"),
        ({"labels": {"I-GIVEN_NAME": "personne"}}, r"^detectors\.pii_tok\.options\.labels"),
        ({"flag": ["inconnue"]}, r"^detectors\.pii_tok\.options\.flag"),
    ],
)
def test_option_errors_name_the_detector(options, message):
    with pytest.raises(ConfigError, match=message):
        check_options("pii_tok", options)
    with pytest.raises(ConfigError, match=message):
        resolved_options("pii_tok", options)


def test_custom_model_needs_labels_message():
    with pytest.raises(ConfigError, match=re.escape("types without B-/I- prefix")):
        check_options("pii_tok", {"model": "org/pii", "revision": SHA})


def test_transformers_sha256_names_the_transformers_files():
    check_options("t", {"backend": "transformers", "sha256": {"model.safetensors": "0" * 64}})


def test_resolved_defaults_and_built_name(seen):
    assert resolved_options("x", {})["person_label"] == "personne"
    with pytest.warns(Warning, match=r"^detectors\.pii_tok: model org/pii without revision"):
        build_token_pii_detector("pii_tok", {"model": "org/pii", "labels": LABELS, "sha256": {}})


def test_load_errors_name_the_detector_and_the_model(seen, tmp_path):
    partial = tmp_path / "partial"
    fakes.write_model(partial)
    (partial / "tokenizer.json").unlink()
    missing = TokenPiiDetector(name="pii_tok", model=str(partial), labels=LABELS, sha256={})
    with pytest.raises(ConfigError, match=r"^detectors\.pii_tok: .*tokenizer\.json"):
        missing.load()
    hub = TokenPiiDetector(name="pii_tok", model="org/absent", revision=SHA, labels=LABELS)
    seen["hub"] = tmp_path / "empty"
    with pytest.raises(
        ConfigError, match=r"^detectors\.pii_tok: cannot get config\.json"
    ) as hub_error:
        hub.load()
    assert "not a token-classification export (expected config.json with id2label, " in str(
        hub_error.value
    )
    assert "tokenizer.json and the model file; check model, subfolder and model_file)" in str(
        hub_error.value
    )
    broken = tmp_path / "broken"
    fakes.write_model(broken)
    (broken / "config.json").write_text("{", encoding="utf-8")
    with pytest.raises(
        ConfigError,
        match=rf"^detectors\.pii_tok: unreadable config\.json of {re.escape(str(broken))}",
    ):
        TokenPiiDetector(name="pii_tok", model=str(broken), labels=LABELS, sha256={}).load()
    other = tmp_path / "other"
    fakes.write_model(other, config={"architectures": ["BertModel"], "id2label": {"0": "O"}})
    with pytest.raises(ConfigError, match=r"^detectors\.pii_tok: .*module:Class"):
        TokenPiiDetector(name="pii_tok", model=str(other), labels=LABELS, sha256={}).load()


def test_unknown_label_lists_the_model_types_without_o(seen):
    detector = TokenPiiDetector(
        name="pii_tok", model=seen["local"], labels={"NOPE": "personne"}, sha256={}
    )
    with pytest.raises(
        ConfigError, match=r"^detectors\.pii_tok\.options\.labels: \['NOPE'\] not produced"
    ) as error:
        detector.load()
    assert "'GIVEN_NAME'" in str(error.value) and "'O'" not in str(error.value)


def test_gliner_v1_hint(tmp_path, seen):
    v1 = tmp_path / "v1"
    v1.mkdir()
    (v1 / "gliner_config.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ConfigError, match=r"^detectors\.pii_tok: ") as error:
        TokenPiiDetector(name="pii_tok", model=str(v1), labels=LABELS, sha256={}).load()
    assert "GLiNER (v1) model (gliner_config.json), not a token-classification model" in str(
        error.value
    )
    assert "token-pii reads config.json + tokenizer.json + model weights" in str(error.value)


def test_unpinned_warning_names_the_detector(seen):
    with pytest.warns(Warning, match=r"detectors\.pii_tok"):
        TokenPiiDetector(name="pii_tok", model="org/pii", labels=LABELS, sha256={})
