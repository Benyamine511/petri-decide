"""TP-4: ``token-pii`` with ``backend: transformers`` (PyTorch), same decoding as ONNX.

The files are fetched at the pinned revision then loaded from that directory
(``local_files_only``): the tokenizer cannot follow another revision (the gliner2 2.2.0
bug, see docs/detectors.md), weights are read from ``model.safetensors`` only and no remote
code is executed.
"""

from __future__ import annotations

import contextlib
import sys
import types

import pytest

import token_pii_fakes as fakes
from petri_decide.routing import gliner
from petri_decide.routing.token_pii import (
    DEFAULT_MODEL,
    DEFAULT_REVISION,
    DEFAULT_SHA256,
    TokenPiiDetector,
)


class Rows(list):
    def tolist(self):
        return list(self)


@pytest.fixture(autouse=True)
def _fresh_cache():
    gliner.clear_shared_models()
    yield
    gliner.clear_shared_models()


@pytest.fixture
def seen(monkeypatch, tmp_path):
    seen: dict = {"hub": tmp_path / "hub"}
    fakes.install(monkeypatch, seen)
    root = tmp_path / "hub"
    root.mkdir()
    fakes.write_model(root, model_file="model.safetensors")
    (root / "tokenizer_config.json").write_text("{}", encoding="utf-8")
    monkeypatch.setitem(
        DEFAULT_SHA256,
        "transformers",
        {
            "model.safetensors": __import__("hashlib")
            .sha256((root / "model.safetensors").read_bytes())
            .hexdigest()
        },
    )

    class Tokenizer:
        def __call__(self, text, **options):
            seen.setdefault("calls", []).append(options)
            encoding = fakes.Encoding(text)
            return {
                "input_ids": encoding.ids,
                "attention_mask": encoding.attention_mask,
                "offset_mapping": [list(o) for o in encoding.offsets],
                "special_tokens_mask": encoding.special_tokens_mask,
            }

    class AutoTokenizer:
        @staticmethod
        def from_pretrained(path, **options):
            seen.setdefault("tokenizer", []).append((path, options))
            return Tokenizer()

    class Model:
        def eval(self):
            seen["eval"] = True
            return self

        def __call__(self, input_ids, attention_mask):
            seen.setdefault("masks", []).append(attention_mask)
            (ids,) = input_ids
            return types.SimpleNamespace(
                logits=[Rows(fakes.logits_for(fakes.word_of(i)) for i in ids)]
            )

    class AutoModelForTokenClassification:
        @staticmethod
        def from_pretrained(path, **options):
            seen.setdefault("model", []).append((path, options))
            return Model()

    monkeypatch.setitem(
        sys.modules,
        "transformers",
        types.SimpleNamespace(
            AutoTokenizer=AutoTokenizer,
            AutoModelForTokenClassification=AutoModelForTokenClassification,
        ),
    )
    monkeypatch.setitem(
        sys.modules,
        "torch",
        types.SimpleNamespace(
            tensor=lambda x: x,
            inference_mode=contextlib.nullcontext,
            set_num_threads=lambda n: seen.update(threads=n),
        ),
    )
    return seen


def test_transformers_backend_loads_safetensors_from_the_pinned_files(seen, tmp_path):
    detector = TokenPiiDetector(backend="transformers", threads=3)
    assert (detector.subfolder, detector.model_file) == ("", "model.safetensors")
    assert detector.sha256 == DEFAULT_SHA256["transformers"]
    assert detector("je suis Jean Dupont") is True
    assert detector("appelle john") is True and detector("bonjour") is False
    assert {f for _, f, _ in seen["downloads"]} == {
        "config.json",
        "tokenizer.json",
        "tokenizer_config.json",
        "model.safetensors",
    }
    assert {(r, v) for r, _, v in seen["downloads"]} == {(DEFAULT_MODEL, DEFAULT_REVISION)}
    directory = str(tmp_path / "hub")
    assert seen["tokenizer"] == [(directory, {"local_files_only": True})]
    assert seen["model"] == [
        (directory, {"local_files_only": True, "use_safetensors": True, "trust_remote_code": False})
    ]
    assert seen["eval"] and seen["threads"] == 3
    assert seen["masks"][0] == [[1, 1, 1, 1, 1, 1]]  # <s> je suis Jean Dupont </s>
    assert seen["calls"][0] == {"return_offsets_mapping": True, "return_special_tokens_mask": True}
    assert [(c, t) for c, t, _ in detector.entities_found("je suis Jean Dupont")] == [
        ("personne", "Jean"),
        ("personne", "Dupont"),
    ]


def test_both_backends_find_the_same_entities(seen, tmp_path):
    fakes.write_model(tmp_path / "hub" / "int8", model_file="model_int8.onnx")
    onnx = TokenPiiDetector(sha256={})
    torch = TokenPiiDetector(backend="transformers", sha256={})
    for text in ("je suis Jean Dupont", "facture FA-2025-846493 à Paris", "appelle john"):
        assert onnx.entities(text) == torch.entities(text)


def test_without_threads_torch_is_left_alone(seen):
    TokenPiiDetector(backend="transformers").load()
    assert "threads" not in seen
