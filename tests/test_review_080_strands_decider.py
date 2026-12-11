"""0.8.0.dev0 reviews of the ``strands-decider`` router and of the supply chain pins.

- R8-1 (Tests): the renormalization was tested inside its tolerance band only; strings
  (``"0.9"``), booleans, ``None``, ``NaN``, infinities and negative values were turned
  into floats or let through to the gate.
- RC-02 (RevueCode): a relative ``model:`` was resolved from the current directory, not
  from the configuration folder, then fell back on a Hub download of a same-named repo;
  ``doctor`` did the same. S8-2 (SecOps): a directory planted in the current directory
  under the repository name was loaded instead of the Hub model.
- RC-03 / S8-5: ``describe()`` gave the default Qwen base for any checkpoint.
- RC-08: ``petri_decide.routing.clear_shared_models()`` did not free the Strands engine.
- S8-2: the strict mode only required a commit, not the hashes (``sha256: {}``,
  ``base_sha256: {}``, another full commit, a local directory without sha256).
- S8-3: ``token-pii`` with ``revision`` written explicitly at its default commit lost the
  default hashes silently.
"""

# ruff: noqa: F811 (the fakes fixture of test_strands_decider, imported, is a parameter)
from __future__ import annotations

import importlib.util
import json
import math
import types
import warnings
from pathlib import Path
from typing import Any

import pytest
import yaml

import petri_decide
import test_strands_decider
from petri_decide import ConfigError, Orchestrator, SupplyChainWarning
from petri_decide.doctor import diagnose
from petri_decide.errors import ContractViolation
from petri_decide.routing import gliner, strands_decider
from petri_decide.routing.labels import LabelSpec
from test_strands_decider import (  # noqa: F401 (fixtures)
    BASE_REVISION,
    LABELS,
    PIN,
    _fresh,
    checkpoint,
    config,
    fakes,
    sha,
)

OTHER_COMMIT = "a" * 40
LABELS3 = [*LABELS, LabelSpec("x", "go", "")]


@pytest.fixture(autouse=True)
def _raw_answers(monkeypatch):
    """The fake engine of test_strands_decider picks its answer with max(), which cannot
    compare a string with a float: return the scores as given (what is under test is the
    router's reading of them)."""
    original = test_strands_decider.FakeEngine.ask

    def ask(self: Any, state: Any, questions: dict[str, Any]) -> Any:
        if self.scores is None:
            return original(self, state, questions)
        self.asked.append((state, questions))
        (name, question), *_ = questions.items()
        probabilities = {o: self.scores.get(o, 0.0) for o in question.criteria}
        answer = types.SimpleNamespace(type="choice", probabilities=probabilities)
        return types.SimpleNamespace(model="fake", answers={name: answer})

    monkeypatch.setattr(test_strands_decider.FakeEngine, "ask", ask)


def _router(tmp_path: Path, **options: Any) -> strands_decider.StrandsDeciderRouter:
    return strands_decider.StrandsDeciderRouter(
        str(checkpoint(tmp_path / "ck")), base_sha256={}, **options
    )


# -- R8-1: renormalization bounds and strict values ------------------------------------------


@pytest.mark.parametrize(
    ("scores", "labels"),
    [
        ({"auto": 0.50005, "manuel": 0.50005}, LABELS),  # 1.0001: 2 x half a unit
        ({"auto": 0.4, "manuel": 0.30015, "x": 0.3}, LABELS3),  # 1.00015: 3 x half a unit
        ({"auto": 0.6000001, "manuel": 0.4000001}, LABELS),
    ],
    ids=["1.0001-two-labels", "1.00015-three-labels", "1.0000002"],
)
def test_rounding_inside_the_band_is_normalized_with_proportions_kept(
    fakes, tmp_path, scores, labels
):
    fakes.scores = scores
    probabilities = _router(tmp_path).probabilities("x", labels, "q")
    total = sum(probabilities.values())
    assert 1.0 - 1e-12 <= total <= 1.0
    for name, value in scores.items():
        assert probabilities[name] == pytest.approx(value / sum(scores.values()), abs=1e-12)


@pytest.mark.parametrize(
    ("scores", "labels"),
    [
        ({"auto": 0.50005, "manuel": 0.50005001}, LABELS),  # 1.00010001
        ({"auto": 0.5001, "manuel": 0.5001}, LABELS),  # 1.0002
        ({"auto": 0.4, "manuel": 0.30016, "x": 0.3}, LABELS3),  # 1.00016
        ({"auto": 0.9, "manuel": 0.6}, LABELS),  # 1.5
        ({"auto": 0.4999, "manuel": 0.4999}, LABELS),  # 0.9998: below 1, untouched
    ],
    ids=["1.00010001", "1.0002", "1.00016-three-labels", "1.5", "0.9998"],
)
def test_sums_outside_the_band_are_left_to_the_gate(fakes, tmp_path, scores, labels):
    fakes.scores = scores
    assert _router(tmp_path).probabilities("x", labels, "q") == scores


@pytest.mark.parametrize(
    "value",
    ["0.9", True, None, math.nan, math.inf, -math.inf, -0.1, 1.5, b"0.9"],
    ids=["string", "bool", "none", "nan", "inf", "-inf", "negative", "above-one", "bytes"],
)
def test_a_non_probability_value_is_a_contract_violation(fakes, tmp_path, value):
    fakes.scores = {"auto": value, "manuel": 0.1}
    with pytest.raises(ContractViolation, match="strands-decider"):
        _router(tmp_path).probabilities("x", LABELS, "q")


def test_a_string_probability_routes_to_the_fallback(fakes, tmp_path):
    fakes.scores = {"auto": "0.9", "manuel": "0.1"}
    cfg = config(
        {"type": "strands-decider", "model": str(checkpoint(tmp_path / "ck")), "base_sha256": {}}
    )
    orchestrator = Orchestrator(cfg)
    with pytest.raises(ContractViolation, match="is a str"):
        orchestrator.gates["tri"].decide("demande auto")
    result = orchestrator.run("demande auto")  # fail-closed: never the automatic route
    assert "go" not in result.path, (result.path, result.errors)
    assert any("ContractViolation" in error for error in result.errors), result.errors


def test_integer_probabilities_are_accepted(fakes, tmp_path):
    fakes.scores = {"auto": 1, "manuel": 0}
    assert _router(tmp_path).probabilities("x", LABELS, "q") == {"auto": 1.0, "manuel": 0.0}


# -- RC-02 / S8-2: local model paths ---------------------------------------------------------


def _write(tmp_path: Path, router: dict[str, Any]) -> Path:
    path = tmp_path / "proj" / "w.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(config(router), allow_unicode=True), encoding="utf-8")
    return path


@pytest.mark.parametrize("model", ["models/sd", "./models/sd"])
def test_relative_model_is_resolved_from_the_configuration_folder(
    fakes, tmp_path, monkeypatch, model
):
    directory = checkpoint(tmp_path / "proj" / "models" / "sd")
    path = _write(tmp_path, {"type": "strands-decider", "model": model, "base_sha256": {}})
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    router = Orchestrator(path).gates["tri"].router
    router.load()
    assert fakes.downloads == []
    assert Path(fakes.loads[0].path) == directory.resolve()


@pytest.mark.parametrize("model", ["./missing", "../missing", "/nonexistent/sd-checkpoint"])
def test_an_explicit_local_path_that_does_not_exist_is_an_error(fakes, tmp_path, model):
    path = _write(tmp_path, {"type": "strands-decider", "model": model, "base_sha256": {}})
    with pytest.raises(ConfigError, match="local directory not found"):
        Orchestrator(path)
    with pytest.raises(ConfigError, match="local directory not found"):
        strands_decider.StrandsDeciderRouter(model, base_sha256={})
    assert fakes.downloads == []


def test_a_directory_named_like_the_repository_in_the_cwd_does_not_shadow_the_hub(
    fakes, tmp_path, monkeypatch
):
    checkpoint(tmp_path / "cwd" / "someone" / "decider")
    fakes.snapshots["someone/decider"] = checkpoint(tmp_path / "hub")
    monkeypatch.chdir(tmp_path / "cwd")
    router = strands_decider.StrandsDeciderRouter(
        "someone/decider", revision=OTHER_COMMIT, base_sha256={}
    )
    router.load()
    assert [d["repo_id"] for d in fakes.downloads] == ["someone/decider"]
    # Nor the default model, in the configuration folder or the current directory.
    checkpoint(tmp_path / "cwd" / "StrandsAgents" / "strands-decider-2B-qwen3.5-v1-2610")
    assert strands_decider.StrandsDeciderRouter().local_directory is None


def test_doctor_resolves_a_relative_model_from_the_configuration_folder(
    fakes, tmp_path, monkeypatch
):
    checkpoint(tmp_path / "proj" / "models" / "sd")
    path = _write(tmp_path, {"type": "strands-decider", "model": "models/sd"})
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("petri_decide.doctor._missing_modules", lambda extra: [])
    messages = [c.message for c in diagnose(path).checks]
    assert any("models/sd: local files without sha256" in m for m in messages), messages
    assert not any("models/sd not pinned by a commit" in m for m in messages), messages


# -- RC-03 / S8-5: describe() --------------------------------------------------------------


def test_describe_gives_the_base_of_a_custom_checkpoint(fakes, tmp_path):
    directory = checkpoint(tmp_path / "ck")
    (directory / "strands_decider_config.json").write_text(
        json.dumps({"base_model": "Org/Other-Base", "base_revision": OTHER_COMMIT}),
        encoding="utf-8",
    )
    router = strands_decider.StrandsDeciderRouter(str(directory), base_sha256={})
    before = router.describe()
    assert (before["base_model"], before["base_revision"]) == ("Org/Other-Base", OTHER_COMMIT)
    router.load()
    assert router.describe() == before  # stable: the calibration context does not move


def test_describe_of_another_hub_checkpoint_does_not_claim_the_default_base(fakes):
    described = strands_decider.StrandsDeciderRouter(
        "someone/decider", revision=OTHER_COMMIT, sha256={"head.safetensors": "0" * 64}
    ).describe()
    assert described["base_model"] is None and described["base_revision"] is None


def test_describe_of_the_default_model_keeps_the_pinned_base(fakes):
    described = strands_decider.StrandsDeciderRouter().describe()
    assert (described["base_model"], described["base_revision"]) == (
        "Qwen/Qwen3.5-2B-Base",
        BASE_REVISION,
    )


# -- RC-08: clear_shared_models ------------------------------------------------------------


def test_routing_clear_shared_models_frees_strands_and_gliner(fakes, tmp_path, monkeypatch):
    directory = str(checkpoint(tmp_path / "ck"))
    strands_decider.StrandsDeciderRouter(directory, base_sha256={}).load()
    monkeypatch.setitem(gliner._SHARED, ("probe",), object())
    petri_decide.routing.clear_shared_models()
    assert ("probe",) not in gliner._SHARED
    strands_decider.StrandsDeciderRouter(directory, base_sha256={}).load()
    assert len(fakes.loads) == 2  # reloaded: the first engine was forgotten


# -- S8-2: strict mode requires the hashes -----------------------------------------------------


def _pins(directory: Path) -> dict[str, str]:
    return {name: sha(directory / name) for name in strands_decider._REQUIRED}


@pytest.mark.parametrize(
    "options",
    [
        {"sha256": {}},
        {"base_sha256": {}},
        {"revision": OTHER_COMMIT},
        {"sha256": {"head.safetensors": "0" * 64}},  # partial: the adapter is not pinned
    ],
    ids=["empty-sha256", "empty-base-sha256", "other-commit", "partial-sha256"],
)
def test_strict_mode_refuses_unhashed_hub_checkpoints(fakes, monkeypatch, options):
    with pytest.warns(SupplyChainWarning, match="sha256"):
        strands_decider.StrandsDeciderRouter(**options)
    monkeypatch.setenv("PETRI_DECIDE_STRICT_SUPPLY_CHAIN", "1")
    with pytest.raises(ConfigError, match="strict mode"):
        strands_decider.StrandsDeciderRouter(**options)


def test_strict_mode_refuses_a_local_directory_without_sha256(fakes, tmp_path, monkeypatch):
    directory = checkpoint(tmp_path / "ck")
    base = {"model.safetensors": "0" * 64}
    with pytest.warns(SupplyChainWarning, match="sha256"):
        strands_decider.StrandsDeciderRouter(str(directory), base_sha256=base)
    monkeypatch.setenv("PETRI_DECIDE_STRICT_SUPPLY_CHAIN", "1")
    with pytest.raises(ConfigError, match="strict mode"):
        strands_decider.StrandsDeciderRouter(str(directory), base_sha256=base)
    with warnings.catch_warnings():
        warnings.simplefilter("error", SupplyChainWarning)
        router = strands_decider.StrandsDeciderRouter(
            str(directory), sha256=_pins(directory), base_sha256=base
        )
    assert router.supply_chain_warning is None


def test_the_default_model_passes_the_strict_mode(fakes, monkeypatch):
    monkeypatch.setenv("PETRI_DECIDE_STRICT_SUPPLY_CHAIN", "1")
    router = strands_decider.StrandsDeciderRouter(revision=PIN)
    assert router.sha256 == strands_decider.DEFAULT_SHA256


# -- S8-3: token-pii at its default revision written explicitly --------------------------------


@pytest.mark.parametrize("backend", ["onnx", "transformers"])
def test_token_pii_explicit_default_revision_keeps_the_default_hashes(backend):
    from petri_decide.routing import token_pii

    explicit = token_pii._validated("t", backend=backend, revision=token_pii.DEFAULT_REVISION)
    assert explicit["sha256"] == token_pii.DEFAULT_SHA256[backend]
    assert explicit["sha256"] == token_pii._validated("t", backend=backend)["sha256"]
    # the detector itself (needs the [token-pii] extra; the transformers one needs torch)
    if backend == "onnx" and importlib.util.find_spec("onnxruntime") is not None:
        detector = token_pii.TokenPiiDetector(revision=token_pii.DEFAULT_REVISION)
        assert detector.sha256 == token_pii.DEFAULT_SHA256["onnx"]


def test_security_md_has_a_strands_decider_supply_chain_section():
    text = (Path(__file__).resolve().parents[1] / "SECURITY.md").read_text(encoding="utf-8")
    section = text.split("### Supply chain of `strands-decider`", 1)[1].split("\n### ", 1)[0]
    for needed in ("base_sha256", "PETRI_DECIDE_STRICT_SUPPLY_CHAIN", "pickle", "tokenizer"):
        assert needed in section, needed
