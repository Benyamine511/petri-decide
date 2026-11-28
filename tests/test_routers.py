"""Bundled routers and router factory.

The GLiNER2 adapters are tested against the real surface of the
``gliner2.classification`` API (signatures taken from the source code of gliner2 2.0),
with doubles: the weights cannot be downloaded in the CI.
"""

import hashlib
import sys
import types
from pathlib import Path

import pytest

from petri_decide import ConfigError, GlinerOnnxRouter, GlinerRouter, KeywordRouter, LabelSpec
from petri_decide.routing import DecisionPoint, Example, build_router

LABELS = (
    LabelSpec("simple", "t1", "résumé", keywords=("résum",)),
    LabelSpec("complexe", "t2", "comparaison", keywords=("compar",)),
    LabelSpec("humain", "t3"),
)


def test_keyword_router_counts_prefixes_case_insensitively():
    p = KeywordRouter().probabilities("RÉSUME puis compare et comparaison", LABELS, "")
    assert p["complexe"] > p["simple"] > p["humain"]
    assert sum(p.values()) == pytest.approx(1.0)


def test_keyword_must_start_a_word():
    p = KeywordRouter().probabilities("psychocomparatif", LABELS, "")
    assert p["simple"] == pytest.approx(p["complexe"])


def test_ambiguity_lowers_confidence():
    router = KeywordRouter(ambiguity=("ou bien",))
    clear = router.probabilities("compare A", LABELS, "")["complexe"]
    vague = router.probabilities("compare A ou bien B", LABELS, "")["complexe"]
    assert vague < clear


def test_prior_and_validation():
    p = KeywordRouter(prior={"humain": 2.0}).probabilities("rien", LABELS, "")
    assert max(p, key=p.get) == "humain"
    with pytest.raises(ValueError, match="must be > 0"):
        KeywordRouter(weight=0)
    assert KeywordRouter().describe()["type"] == "keyword"


def _fake_gliner(monkeypatch, seen):
    class Schema:
        def single(self, name, labels, **kw):
            seen.update(name=name, labels=labels, **kw)
            return self

    class Result:
        def probabilities(self, task):
            seen["task"] = task
            return {"simple": 0.1, "complexe": 0.8, "humain": 0.1}

    class Classifier:
        @classmethod
        def from_pretrained(cls, repo_or_dir, *, device=None, dtype=None, **kwargs):
            seen.update(model=repo_or_dir, device=device)
            return cls()

        def eval(self):
            return self

        def classify(self, text, schema):
            seen.setdefault("classified", []).append(text)
            return Result()

    module = types.SimpleNamespace(Classifier=Classifier, ClassificationSchema=Schema)
    monkeypatch.setitem(sys.modules, "gliner2.classification", module)
    monkeypatch.setitem(
        sys.modules,
        "torch",
        types.SimpleNamespace(set_num_threads=lambda n: seen.update(threads=n)),
    )


def test_gliner_adapter_uses_the_real_api_shape(monkeypatch):
    seen = {}
    _fake_gliner(monkeypatch, seen)
    router = GlinerRouter(threads=4, examples=[("Traduis", "simple")])
    p = router.probabilities("Compare A et B", LABELS, "Quel traitement ?")
    router.probabilities("Encore", LABELS, "Quel traitement ?")  # schema cached
    assert p["complexe"] == 0.8
    assert seen["model"] == "fastino/GLiNER2.5-multi-Decide" and seen["device"] == "cpu"
    assert seen["name"] == "route" and seen["task"] == "route"
    assert seen["activation"] == "softmax" and seen["threads"] == 4
    assert seen["labels"] == {"simple": "résumé", "complexe": "comparaison", "humain": None}
    assert seen["instruction"] == "Quel traitement ?"
    assert seen["examples"] == (("Traduis", "simple"),)
    # 0.5.1: everything that changes the probabilities, compared in full (Tests T2-6).
    assert router.describe() == {
        "type": "gliner",
        "model": "fastino/GLiNER2.5-multi-Decide",
        "revision": None,
        "device": "cpu",
        "task": "route",
        "default_instruction": "",
        "examples": "sha256:cfb6b6211f00d4a9330b8ca3a71a276ffc704759e908ab8456c4a6d7cfb206ef",
    }


def test_gliner_onnx_adapter(tmp_path, monkeypatch):
    (tmp_path / "gliner_onnx.py").write_text(
        "class Task:\n"
        "    def __init__(self, name, labels, instruction):\n"
        "        self.name, self.labels, self.instruction = name, labels, instruction\n"
        "class GlinerOnnx:\n"
        "    def __init__(self, model, tokenizer):\n"
        "        self.model, self.tokenizer = model, tokenizer\n"
        "    def probabilities(self, text, tasks):\n"
        "        t = tasks[0]\n"
        "        return {t.name: {n: 1.0 / len(t.labels) for n in t.labels}}\n"
    )
    monkeypatch.delitem(sys.modules, "gliner_onnx", raising=False)
    monkeypatch.syspath_prepend(str(tmp_path))
    # 0.4: the files of the export are checked at construction.
    (tmp_path / "model_int8.onnx").write_bytes(b"")
    (tmp_path / "tokenizer.json").write_text("{}")
    router = GlinerOnnxRouter(tmp_path, model_file="model_int8.onnx")
    p = router.probabilities("x", LABELS, "")
    assert p == pytest.approx({"simple": 1 / 3, "complexe": 1 / 3, "humain": 1 / 3})
    assert router._model.model.endswith("model_int8.onnx")
    assert router.describe() == {  # compared in full (Tests T2-6)
        "type": "gliner-onnx",
        "export_dir": str(tmp_path),
        "model_file": "model_int8.onnx",
        "model_size": 0,
        "runtime_sha256": _sha256(tmp_path / "gliner_onnx.py"),
        "tokenizer_sha256": _sha256(tmp_path / "tokenizer.json"),
        "sha256": {},
        "task": "route",
        "default_instruction": "Which label fits?",
        "examples": "sha256:4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945",
        "threads": None,
        "serialize": False,
    }
    monkeypatch.delitem(sys.modules, "gliner_onnx", raising=False)


def _sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _point(router):
    return DecisionPoint(
        name="p",
        source="s",
        labels=LABELS,
        fallback="t3",
        router=router,
        examples=(Example("Résume", "simple"), Example("x", "fallback")),
    )


def test_build_router(monkeypatch, tmp_path):
    keyword = build_router(_point({"type": "keyword", "weight": 2.0}), Path())
    assert isinstance(keyword, KeywordRouter) and keyword.weight == 2.0
    seen = {}
    _fake_gliner(monkeypatch, seen)
    gliner = build_router(_point({"type": "gliner", "threads": 2}), Path())
    assert isinstance(gliner, GlinerRouter)
    assert seen["threads"] == 2
    # 0.4.1: explicit few-shot (few_shot: true), identical for gliner and gliner-onnx;
    # by default the examples are only checks.
    assert gliner._examples == ()
    few_shot = build_router(_point({"type": "gliner", "few_shot": True}), Path())
    assert few_shot._examples == (("Résume", "simple"),)  # "fallback" examples are excluded


@pytest.mark.parametrize(
    ("spec", "message"),
    [
        ({"type": "magic"}, "unknown"),
        ({"type": "keyword", "colour": 1}, "colour"),
        ({"type": "gliner-onnx"}, "export_dir"),
    ],
)
def test_build_router_errors(spec, message):
    with pytest.raises(ConfigError, match=message):
        build_router(_point(spec), Path())


def test_build_gliner_onnx_router_resolves_relative_export_dir(tmp_path, monkeypatch):
    export = tmp_path / "export"
    export.mkdir()
    (export / "gliner_onnx.py").write_text(
        "class Task:\n    def __init__(self, *a):\n        pass\n"
        "class GlinerOnnx:\n    def __init__(self, model, tokenizer):\n        self.model = model\n"
    )
    monkeypatch.delitem(sys.modules, "gliner_onnx", raising=False)
    monkeypatch.syspath_prepend(str(export))
    (export / "model.onnx").write_bytes(b"")  # 0.4: files checked at construction
    (export / "tokenizer.json").write_text("{}")
    router = build_router(_point({"type": "gliner-onnx", "export_dir": "export"}), tmp_path)
    assert isinstance(router, GlinerOnnxRouter)
    assert router._model.model == str(export / "model.onnx")
    monkeypatch.delitem(sys.modules, "gliner_onnx", raising=False)
