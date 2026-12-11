"""0.8.0: ``strands-decider`` router, Strands Decider 2B as the local decision router.

Strands Decider (strands-labs, Apache-2.0) is a decision model: a Qwen3.5-2B-Base torso
with a LoRA adapter and a pointer head that scores the options of a typed question
(``choice``: one of N options, with a calibrated probability per option). It replaces
GLiNER2 as the recommended local model router (GLiNER stays, legacy).

The tests use a fake ``strands_decider`` package and a fake ``huggingface_hub`` (no
network, no PyTorch): they pin the contract of the router (question sent, probabilities
returned, supply chain checked *before* anything is loaded, no pickle).
"""

from __future__ import annotations

import hashlib
import json
import sys
import threading
import tomllib
import types
import warnings
from pathlib import Path
from typing import Any

import pytest
import yaml
from packaging.requirements import Requirement

import petri_decide
from helpers import base_config
from petri_decide import ConfigError, Orchestrator, SupplyChainWarning
from petri_decide.config.loader import load_config
from petri_decide.doctor import diagnose
from petri_decide.routing import strands_decider
from petri_decide.routing.labels import LabelSpec

ROOT = Path(__file__).resolve().parents[1]
BASE_REVISION = "b1485b2fa6dfa1287294f269f5fb618e03d52d7c"
PIN = "4d27d8d7edcfd6616806c8684e20e2673684e283"


# -- fakes ----------------------------------------------------------------------------------


class FakeChoiceQuestion:
    def __init__(self, *, instructions: Any, criteria: dict[str, Any]) -> None:
        if len(criteria) < 2:
            raise ValueError("choice requires at least 2 options")
        self.type = "choice"
        self.instructions = instructions
        self.criteria = criteria


class FakeEngine:
    def __init__(self, path: str, device: str, scores: dict[str, float] | None) -> None:
        self.path, self.device, self.scores = path, device, scores
        self.asked: list[tuple[Any, dict[str, Any]]] = []

    def ask(self, state: Any, questions: dict[str, Any]) -> Any:
        self.asked.append((state, questions))
        (name, question), *_ = questions.items()
        options = list(question.criteria)
        if self.scores is not None:
            probabilities = {o: self.scores.get(o, 0.0) for o in options}
        else:  # the option whose name appears in the text wins
            hits = [o for o in options if o in str(state)]
            probabilities = {
                o: (0.9 if o in hits[:1] else 0.1 / (len(options) - 1)) for o in options
            }
            if not hits:
                probabilities = {o: 1 / len(options) for o in options}
        best = max(probabilities, key=probabilities.__getitem__)
        answer = types.SimpleNamespace(
            type="choice", choice=best, probabilities=probabilities, confidence=0.5
        )
        return types.SimpleNamespace(model="fake", answers={name: answer})


class Fakes:
    """Records the loads and downloads of the fake packages."""

    def __init__(self) -> None:
        self.loads: list[FakeEngine] = []
        self.downloads: list[dict[str, Any]] = []
        self.snapshots: dict[str, Path] = {}
        self.scores: dict[str, float] | None = None

    def load_engine(self, checkpoint: str, *, device: str = "cuda", **_: Any) -> FakeEngine:
        engine = FakeEngine(checkpoint, device, self.scores)
        self.loads.append(engine)
        return engine

    def snapshot_download(self, repo_id: str, **kwargs: Any) -> str:
        self.downloads.append({"repo_id": repo_id, **kwargs})
        return str(self.snapshots[repo_id])


@pytest.fixture(autouse=True)
def _fresh():
    strands_decider.clear_shared_models()
    yield
    strands_decider.clear_shared_models()


@pytest.fixture
def fakes(monkeypatch) -> Fakes:
    state = Fakes()
    package = types.ModuleType("strands_decider")
    package.__path__ = []  # a package
    infer = types.ModuleType("strands_decider.infer")
    infer.load_engine = state.load_engine
    schema = types.ModuleType("strands_decider.schema")
    schema.ChoiceQuestion = FakeChoiceQuestion
    hub = types.ModuleType("huggingface_hub")
    hub.snapshot_download = state.snapshot_download
    monkeypatch.setitem(sys.modules, "strands_decider", package)
    monkeypatch.setitem(sys.modules, "strands_decider.infer", infer)
    monkeypatch.setitem(sys.modules, "strands_decider.schema", schema)
    monkeypatch.setitem(sys.modules, "huggingface_hub", hub)
    monkeypatch.delenv("PETRI_DECIDE_STRICT_SUPPLY_CHAIN", raising=False)
    return state


def checkpoint(directory: Path, *, base_revision: str | None = BASE_REVISION) -> Path:
    """A fake Strands Decider checkpoint (the files of the real one, dummy contents)."""
    (directory / "lora").mkdir(parents=True)
    (directory / "strands_decider_config.json").write_text(
        json.dumps({"base_model": "Qwen/Qwen3.5-2B-Base", "use_lora": True}), encoding="utf-8"
    )
    provenance = {"base_model": "Qwen/Qwen3.5-2B-Base"}
    if base_revision is not None:
        provenance["base_model_revision"] = base_revision
    (directory / "provenance.json").write_text(json.dumps(provenance), encoding="utf-8")
    for name in ("head.safetensors", "lora/adapter_model.safetensors"):
        (directory / name).write_bytes(b"weights of " + name.encode())
    for name in ("lora/adapter_config.json", "tokenizer.json", "tokenizer_config.json"):
        (directory / name).write_text("{}", encoding="utf-8")
    return directory


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def config(router: dict[str, Any]) -> dict[str, Any]:
    cfg = base_config()
    cfg["routing"]["router"] = router
    cfg["routing"]["instruction"] = "Quelle file traite cette demande ?"
    cfg["routing"]["labels"]["auto"]["description"] = "calcul automatique"
    return cfg


LABELS = [LabelSpec("auto", "go", "calcul automatique"), LabelSpec("manuel", "to_review", "")]


# -- construction, configuration ------------------------------------------------------------


def test_public_api_and_router_type():
    assert petri_decide.StrandsDeciderRouter is strands_decider.StrandsDeciderRouter
    assert "strands-decider" in petri_decide.routing.factory.ROUTER_TYPES
    assert strands_decider.StrandsDeciderRouter.thread_safe is True


def test_default_model_is_pinned_by_commit_and_sha256(fakes):
    with warnings.catch_warnings():
        warnings.simplefilter("error", SupplyChainWarning)
        router = strands_decider.StrandsDeciderRouter()
    assert router.model == "StrandsAgents/strands-decider-2B-qwen3.5-v1-2610"
    assert router.revision == PIN
    assert router.sha256 == strands_decider.DEFAULT_SHA256
    assert router.base_sha256 == strands_decider.DEFAULT_BASE_SHA256
    assert router.supply_chain_warning is None
    # The official MANIFEST.sha256 values of the release (verified 2026-12-11).
    assert router.sha256["head.safetensors"].startswith("ace56742545b")
    assert router.sha256["lora/adapter_model.safetensors"].startswith("ae1d0cd1ac3e")
    assert strands_decider.BASE_MODEL == "Qwen/Qwen3.5-2B-Base"
    assert strands_decider.BASE_REVISION == BASE_REVISION


def test_built_from_the_configuration_without_loading(fakes):
    orchestrator = Orchestrator(config({"type": "strands-decider", "threads": 2}))
    router = orchestrator.gates["tri"].router
    assert isinstance(router, strands_decider.StrandsDeciderRouter)
    assert router.threads == 2 and not router.loaded and fakes.loads == []


@pytest.mark.parametrize(
    ("router", "message"),
    [
        ({"type": "strands-decider", "few_shot": True}, "unknown key"),
        ({"type": "strands-decider", "threads": 0}, "threads"),
        ({"type": "strands-decider", "device": 3}, "device"),
        ({"type": "strands-decider", "default_instruction": 7}, "default_instruction"),
        ({"type": "strands-decider", "revision": "main;rm"}, "revision"),
        ({"type": "strands-decider", "sha256": {"head.safetensors": "zz"}}, "sha256"),
        ({"type": "strands-decider", "sha256": {"../x": "0" * 64}}, "sha256"),
        ({"type": "strands-decider", "base_sha256": ["x"]}, "base_sha256"),
    ],
)
def test_invalid_options_are_refused(fakes, router, message):
    with pytest.raises(ConfigError, match=message):
        Orchestrator(config(router))


def test_missing_extra_names_the_install(monkeypatch):
    monkeypatch.setitem(sys.modules, "strands_decider", None)
    monkeypatch.setitem(sys.modules, "strands_decider.infer", None)
    router = strands_decider.StrandsDeciderRouter()
    with pytest.raises(ConfigError, match=r'pip install "petri-decide\[strands-decider\]"'):
        router.load()


def test_hub_model_without_revision_warns_and_strict_mode_refuses(fakes, monkeypatch):
    with pytest.warns(SupplyChainWarning, match="without revision"):
        router = strands_decider.StrandsDeciderRouter("someone/other-decider")
    assert router.revision is None and router.sha256 == {}
    monkeypatch.setenv("PETRI_DECIDE_STRICT_SUPPLY_CHAIN", "1")
    with pytest.raises(ConfigError, match="strict mode"):
        strands_decider.StrandsDeciderRouter("someone/other-decider")
    with pytest.raises(ConfigError, match="strict mode"):
        strands_decider.StrandsDeciderRouter("someone/other-decider", revision="main")


# -- question and probabilities ---------------------------------------------------------


def test_question_sent_and_probabilities_returned(fakes, tmp_path):
    router = strands_decider.StrandsDeciderRouter(str(checkpoint(tmp_path / "ck")), base_sha256={})
    probabilities = router.probabilities("un calcul auto", LABELS, "Quelle file ?")
    assert probabilities == pytest.approx({"auto": 0.9, "manuel": 0.1})
    (engine,) = fakes.loads
    assert engine.path == str(tmp_path / "ck") and engine.device == "cpu"
    state, questions = engine.asked[0]
    assert state == "un calcul auto"
    (question,) = questions.values()
    assert question.instructions == "Quelle file ?"
    # Label names are the options; an empty description is sent as a bare label.
    assert question.criteria == {"auto": "calcul automatique", "manuel": None}


def test_empty_instruction_uses_the_default_instruction(fakes, tmp_path):
    directory = str(checkpoint(tmp_path / "ck"))
    router = strands_decider.StrandsDeciderRouter(directory, base_sha256={})
    router.probabilities("x", LABELS, "")
    question = next(iter(fakes.loads[0].asked[0][1].values()))
    assert question.instructions == strands_decider.DEFAULT_INSTRUCTION
    custom = strands_decider.StrandsDeciderRouter(
        directory, base_sha256={}, default_instruction="Route it.", shared=False
    )
    custom.probabilities("x", LABELS, "")
    assert next(iter(fakes.loads[1].asked[0][1].values())).instructions == "Route it."


def test_rounding_above_one_is_normalized(fakes, tmp_path):
    fakes.scores = {"auto": 0.6000001, "manuel": 0.4000001}
    router = strands_decider.StrandsDeciderRouter(str(checkpoint(tmp_path / "ck")), base_sha256={})
    probabilities = router.probabilities("x", LABELS, "q")
    assert sum(probabilities.values()) <= 1.0
    assert probabilities["auto"] == pytest.approx(0.6)


def test_four_decimal_rounding_is_normalized(fakes, tmp_path):
    # strands-decider 0.4.0 rounds each probability to 4 decimals: sums of 1.0001 measured
    fakes.scores = {"auto": 0.33335, "manuel": 0.33335, "x": 0.33335}
    labels = [*LABELS, LabelSpec("x", "go", "")]
    router = strands_decider.StrandsDeciderRouter(str(checkpoint(tmp_path / "ck")), base_sha256={})
    probabilities = router.probabilities("x", labels, "q")
    assert sum(probabilities.values()) <= 1.0 + 1e-12


def test_a_single_label_is_a_clear_error(fakes, tmp_path):
    router = strands_decider.StrandsDeciderRouter(str(checkpoint(tmp_path / "ck")), base_sha256={})
    with pytest.raises(ConfigError, match="at least 2 labels"):
        router.probabilities("x", LABELS[:1], "q")


def test_gate_routes_with_the_decider(fakes, tmp_path):
    cfg = config(
        {"type": "strands-decider", "model": str(checkpoint(tmp_path / "ck")), "base_sha256": {}}
    )
    orchestrator = Orchestrator(cfg)
    decision = orchestrator.gates["tri"].decide("demande auto de calcul")
    assert decision.label == "auto" and decision.transition == "go"
    fallback = orchestrator.gates["tri"].decide("rien")  # 0.5 / 0.5 < tau 0.6
    assert fallback.transition == "to_review"


def test_model_shared_and_loaded_once(fakes, tmp_path):
    directory = str(checkpoint(tmp_path / "ck"))
    one = strands_decider.StrandsDeciderRouter(directory, base_sha256={})
    two = strands_decider.StrandsDeciderRouter(directory, base_sha256={})
    threads = [
        threading.Thread(target=router.probabilities, args=("x", LABELS, "q"))
        for router in (one, two) * 4
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(fakes.loads) == 1 and one.loaded and two.loaded


def test_describe_holds_what_changes_the_probabilities(fakes):
    described = strands_decider.StrandsDeciderRouter().describe()
    assert described["type"] == "strands-decider"
    assert described["model"] == "StrandsAgents/strands-decider-2B-qwen3.5-v1-2610"
    assert described["revision"] == PIN
    assert described["base_model"] == "Qwen/Qwen3.5-2B-Base"
    assert described["base_revision"] == BASE_REVISION
    assert described["default_instruction"] == strands_decider.DEFAULT_INSTRUCTION
    assert described["sha256"] == strands_decider.DEFAULT_SHA256


# -- supply chain -------------------------------------------------------------------------


def test_hub_download_is_pinned_and_never_fetches_pickles(fakes, tmp_path):
    fakes.snapshots["StrandsAgents/strands-decider-2B-qwen3.5-v1-2610"] = checkpoint(tmp_path / "a")
    router = strands_decider.StrandsDeciderRouter(sha256={}, base_sha256={})
    router.load()
    (download,) = fakes.downloads
    assert download["revision"] == PIN
    for pattern in ("*.pt", "*.bin", "*.pkl", "*.pickle", "*.ckpt"):
        assert pattern in download["ignore_patterns"]


def test_sha256_checked_before_any_load(fakes, tmp_path):
    directory = checkpoint(tmp_path / "ck")
    pins = {"head.safetensors": sha(directory / "head.safetensors")}
    strands_decider.StrandsDeciderRouter(str(directory), sha256=pins, base_sha256={}).load()
    assert len(fakes.loads) == 1
    (directory / "head.safetensors").write_bytes(b"tampered")
    router = strands_decider.StrandsDeciderRouter(
        str(directory), sha256=pins, base_sha256={}, shared=False
    )
    with pytest.raises(ConfigError, match=r"head\.safetensors does not match its sha256"):
        router.load()
    assert len(fakes.loads) == 1  # nothing loaded the second time


@pytest.mark.parametrize("pickle", ["slot_head.pt", "lora/adapter_model.bin", "lora/weights.pkl"])
def test_pickle_files_are_refused(fakes, tmp_path, pickle):
    directory = checkpoint(tmp_path / "ck")
    (directory / pickle).write_bytes(b"pickle")
    router = strands_decider.StrandsDeciderRouter(str(directory), base_sha256={})
    with pytest.raises(ConfigError, match="pickle"):
        router.load()
    assert fakes.loads == []


@pytest.mark.parametrize("missing", ["head.safetensors", "lora/adapter_model.safetensors"])
def test_safetensors_weights_are_required(fakes, tmp_path, missing):
    directory = checkpoint(tmp_path / "ck")
    (directory / missing).unlink()
    router = strands_decider.StrandsDeciderRouter(str(directory), base_sha256={})
    with pytest.raises(ConfigError, match=missing.replace(".", r"\.")):
        router.load()
    assert fakes.loads == []


def test_unpinned_base_model_warns_and_strict_mode_refuses(fakes, tmp_path, monkeypatch):
    directory = str(checkpoint(tmp_path / "ck", base_revision=None))
    with pytest.warns(SupplyChainWarning, match="base model Qwen/Qwen3.5-2B-Base"):
        strands_decider.StrandsDeciderRouter(directory, base_sha256={}).load()
    monkeypatch.setenv("PETRI_DECIDE_STRICT_SUPPLY_CHAIN", "1")
    strands_decider.clear_shared_models()
    with pytest.raises(ConfigError, match="strict mode"):
        strands_decider.StrandsDeciderRouter(directory, base_sha256={}).load()


def test_base_weights_checked_at_the_pinned_revision(fakes, tmp_path):
    base = tmp_path / "base"
    base.mkdir()
    (base / "model.safetensors").write_bytes(b"base weights")
    fakes.snapshots["Qwen/Qwen3.5-2B-Base"] = base
    directory = str(checkpoint(tmp_path / "ck"))
    pins = {"model.safetensors": sha(base / "model.safetensors")}
    strands_decider.StrandsDeciderRouter(directory, base_sha256=pins).load()
    (download,) = fakes.downloads
    assert download["repo_id"] == "Qwen/Qwen3.5-2B-Base"
    assert download["revision"] == BASE_REVISION
    assert download["allow_patterns"] == ["model.safetensors"]
    (base / "model.safetensors").write_bytes(b"other")
    with pytest.raises(ConfigError, match="does not match its sha256"):
        strands_decider.StrandsDeciderRouter(directory, base_sha256=pins, shared=False).load()
    assert len(fakes.loads) == 1


# -- calibration, doctor, scaffold, packaging -------------------------------------------------


def test_conformal_calibration_on_the_decider(fakes, tmp_path):
    from test_cli import call

    cfg = config(
        {"type": "strands-decider", "model": str(checkpoint(tmp_path / "ck")), "base_sha256": {}}
    )
    path = tmp_path / "w.yaml"
    path.write_text(yaml.safe_dump(cfg, allow_unicode=True), encoding="utf-8")
    labeled = tmp_path / "l.jsonl"
    rows = [{"text": f"demande auto {i}", "label": "auto"} for i in range(30)]
    rows += [{"text": f"demande manuel {i}", "label": "manuel"} for i in range(30)]
    labeled.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    out = tmp_path / "conformal.json"
    code, _, err = call("calibrate", path, labeled, "--conformal", "--alpha", "0.2", "--out", out)
    assert code == 0, err
    assert json.loads(out.read_text(encoding="utf-8"))
    assert len(fakes.loads) == 1


def test_doctor_reports_the_extra_and_the_pin(fakes, tmp_path, monkeypatch):
    cfg = config({"type": "strands-decider"})
    path = tmp_path / "w.yaml"
    path.write_text(yaml.safe_dump(cfg, allow_unicode=True), encoding="utf-8")
    monkeypatch.setattr(
        "petri_decide.doctor._missing_modules",
        lambda extra: [],  # every extra reported installed (the fakes stand in)
    )
    report = diagnose(path)
    lines = [(c.name, c.status, c.message) for c in report.checks]
    assert any(
        "strands-decider" in message and "pinned" in message and status == "ok"
        for _, status, message in lines
    ), lines
    assert not any(status == "error" for _, status, _ in lines), lines


def test_doctor_names_the_missing_extra(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "strands_decider", None)
    cfg = config({"type": "strands-decider"})
    path = tmp_path / "w.yaml"
    path.write_text(yaml.safe_dump(cfg, allow_unicode=True), encoding="utf-8")
    text = "\n".join(f"{c.status} {c.message}" for c in diagnose(path).checks)
    assert "strands-decider" in text and "error" in text


def test_pyproject_extra_and_mypy_override():
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    extra = [Requirement(r) for r in data["project"]["optional-dependencies"]["strands-decider"]]
    by_name = {r.name.lower().replace("_", "-"): r for r in extra}
    assert "strands-decider" in by_name and "huggingface-hub" in by_name
    assert by_name["strands-decider"].specifier.contains("0.4.0")
    assert not by_name["strands-decider"].specifier.contains("0.5.0")
    modules = [m for o in data["tool"]["mypy"]["overrides"] for m in o["module"]]
    assert "strands_decider.*" in modules


def test_init_template_uses_the_decider(tmp_path, monkeypatch):
    from test_cli import call

    monkeypatch.delenv("PETRI_AUDIT_KEY", raising=False)
    project = tmp_path / "p"
    code, out, _ = call("init", project, "--template", "strands-decider")
    assert code == 0, out
    workflow = yaml.safe_load((project / "workflow.yaml").read_text(encoding="utf-8"))
    assert workflow["routing"]["router"] == {"type": "strands-decider"}
    readme = (project / "README.md").read_text(encoding="utf-8")
    assert 'pip install "petri-decide[strands-decider]"' in readme
    assert load_config(project / "workflow.yaml").points[0].router["type"] == "strands-decider"
    assert call("verify", project / "workflow.yaml", "--no-smoke")[0] == 0


def test_default_template_recommends_the_decider_and_gliner_is_legacy():
    from petri_decide.scaffold import TEMPLATES, render_workflow

    assert TEMPLATES.index("strands-decider") < TEMPLATES.index("gliner")
    text = render_workflow()
    assert "type: strands-decider" in text and "gliner" not in text.lower()
    assert "legacy" in render_workflow("gliner").lower()
