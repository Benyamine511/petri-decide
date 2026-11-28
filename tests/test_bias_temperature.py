"""Optional per-label bias and temperature (0.5.0, GUIDE points 1 and 2)."""

from __future__ import annotations

import io
import json
import math
from dataclasses import replace

import pytest
import yaml

from helpers import EXAMPLES, TEMPLATE, FixedRouter, base_config, load_yaml
from petri_decide import (
    ConfigError,
    ContractViolation,
    LabelBias,
    LabelSpec,
    fit_label_bias,
    load_config,
)
from petri_decide.cli import main
from petri_decide.routing import (
    DecisionGate,
    DecisionPoint,
    LabeledSample,
    adjust_probabilities,
    fit_temperature,
    load_texts,
    sweep_tau,
)
from petri_decide.routing.adjust import check_bias, check_temperature


def softmax(z, temperature=1.0):
    top = max(z)
    e = [math.exp((v - top) / temperature) for v in z]
    return [v / sum(e) for v in e]


def point(**kwargs):
    labels = (LabelSpec("a", "ta"), LabelSpec("b", "tb"), LabelSpec("c", "tc"))
    return DecisionPoint("p", "request", labels, "fb", detectors=(), **kwargs)


# -- adjust_probabilities ------------------------------------------------------------


def test_defaults_return_the_router_output_unchanged():
    probabilities = {"a": 0.123456789, "b": 0.3, "c": 0.0}
    assert adjust_probabilities(probabilities) == probabilities
    assert adjust_probabilities(probabilities) is not probabilities


def test_softmax_router_gives_exactly_softmax_of_shifted_logits():
    z = [1.2, -0.4, 0.3]
    b = {"a": 0.5, "b": -0.2, "c": 0.1}
    temperature = 0.6
    p = dict(zip("abc", softmax(z), strict=True))
    expected = softmax([z[0] - 0.5, z[1] + 0.2, z[2] - 0.1], temperature)
    got = adjust_probabilities(p, temperature=temperature, bias=b)
    assert [got[n] for n in "abc"] == pytest.approx(expected, rel=1e-12)


def test_mass_is_kept_and_zeros_stay_zero():
    p = {"a": 0.3, "b": 0.1, "c": 0.0}
    got = adjust_probabilities(p, temperature=0.5, bias={"a": 2.0, "b": 0.0, "c": -5.0})
    assert sum(got.values()) == pytest.approx(0.4)
    assert got["c"] == 0.0
    assert got["b"] > got["a"]


def test_temperature_keeps_the_ranking():
    p = {"a": 0.5, "b": 0.3, "c": 0.2}
    for temperature in (0.1, 0.5, 2.0, 50.0):
        got = adjust_probabilities(p, temperature=temperature)
        assert got["a"] > got["b"] > got["c"]
    assert adjust_probabilities(p, temperature=0.5)["a"] > 0.5
    assert adjust_probabilities(p, temperature=2.0)["a"] < 0.5


def test_all_zero_and_extreme_values():
    assert adjust_probabilities({"a": 0.0, "b": 0.0}, temperature=0.1) == {"a": 0.0, "b": 0.0}
    got = adjust_probabilities({"a": 1e-300, "b": 1.0 - 1e-12}, temperature=0.01)
    assert got["a"] == 0.0 and got["b"] == pytest.approx(1.0)
    assert all(0.0 <= v <= 1.0 for v in got.values())


@pytest.mark.parametrize("bad", [0, -1, 0.0, 101, math.nan, math.inf, True, "1", None])
def test_invalid_temperatures_are_refused(bad):
    with pytest.raises(ValueError, match="temperature"):
        check_temperature(bad)


def test_bias_must_cover_exactly_the_labels_with_finite_numbers():
    assert check_bias({"a": 1, "b": -0.5}, ["a", "b"]) == {"a": 1.0, "b": -0.5}
    with pytest.raises(ValueError, match="missing labels"):
        check_bias({"a": 1}, ["a", "b"])
    with pytest.raises(ValueError, match="unknown labels"):
        check_bias({"a": 1, "b": 0, "z": 0}, ["a", "b"])
    with pytest.raises(ValueError, match="number"):
        check_bias({"a": "x", "b": 0}, ["a", "b"])
    with pytest.raises(ValueError, match="number"):
        check_bias({"a": True, "b": 0}, ["a", "b"])
    with pytest.raises(ValueError, match="finite"):
        check_bias({"a": math.inf, "b": 0}, ["a", "b"])


# -- gate ------------------------------------------------------------------------------


def test_gate_applies_bias_and_temperature_before_the_threshold():
    router = FixedRouter({"a": 0.5, "b": 0.3, "c": 0.2})
    plain = DecisionGate(point(tau=0.6), router, {})
    assert plain.decide("x").reason == "below_tau"
    sharp = DecisionGate(point(tau=0.6, temperature=0.5), router, {})
    decision = sharp.decide("x")
    assert decision.reason == "confident" and decision.label == "a"
    assert decision.probabilities["a"] == pytest.approx(0.25 / 0.38)
    assert sharp.router_probabilities("x") == {"a": 0.5, "b": 0.3, "c": 0.2}
    fair = DecisionGate(point(tau=0.6, bias={"a": 2.0, "b": 0.0, "c": 0.0}), router, {})
    assert fair.decide("x").reason == "below_tau"
    assert max(fair.raw_probabilities("x"), key=fair.raw_probabilities("x").get) == "b"


def test_gate_checks_the_contract_before_adjusting():
    router = FixedRouter({"a": 0.9, "b": 0.9, "c": 0.0})
    gate = DecisionGate(point(temperature=0.5), router, {})
    with pytest.raises(ContractViolation, match="sum"):
        gate.raw_probabilities("x")


def test_gate_refuses_an_invalid_point_built_in_python():
    with pytest.raises(ConfigError, match="temperature"):
        DecisionGate(point(temperature=0.0), FixedRouter({}), {})
    with pytest.raises(ConfigError, match="bias"):
        DecisionGate(point(bias={"a": 1.0}), FixedRouter({}), {})


# -- LabelBias -------------------------------------------------------------------------


def test_label_bias_round_trip(tmp_path):
    bias = LabelBias({"a": 0.5, "b": -0.5}, point="p", samples=12)
    path = tmp_path / "bias.json"
    bias.save(path)
    assert LabelBias.load(path) == bias
    assert json.loads(path.read_text())["format"] == "petri-decide/label-bias@1"


@pytest.mark.parametrize(
    "data",
    [
        {"format": "other", "offsets": {}},
        {"format": "petri-decide/label-bias@1"},
        {"format": "petri-decide/label-bias@1", "offsets": {"a": "x"}},
        [],
    ],
)
def test_label_bias_refuses_inconsistent_content(data):
    with pytest.raises(ValueError, match="label bias format|offsets"):
        LabelBias.from_dict(data)


# -- fit_label_bias / fit_temperature --------------------------------------------------


def logits_router():
    table = {
        "t1": [2.0, 1.5, -1.0],
        "t2": [1.0, 1.4, 0.0],
        "t3": [0.5, 0.2, 0.8],
        "t4": [3.0, 0.0, 0.1],
    }
    return FixedRouter(fn=lambda text: dict(zip("abc", softmax(table[text]), strict=True)))


def test_fit_label_bias_is_the_centered_mean_logit():
    gate = DecisionGate(point(), logits_router(), {})
    bias = fit_label_bias(gate, ["t1", "t2", "t3", "t4", "   ", "x" * 30_000])
    assert bias.samples == 4 and bias.point == "p"
    assert sum(bias.offsets.values()) == pytest.approx(0.0, abs=1e-12)
    z = {"a": [2.0, 1.0, 0.5, 3.0], "b": [1.5, 1.4, 0.2, 0.0], "c": [-1.0, 0.0, 0.8, 0.1]}
    means = {n: sum(v) / 4 for n, v in z.items()}
    center = sum(means.values()) / 3
    for name in "abc":
        assert bias.offsets[name] == pytest.approx(means[name] - center, rel=1e-9)


def test_fit_label_bias_ignores_the_configured_bias_and_temperature():
    router = logits_router()
    reference = fit_label_bias(DecisionGate(point(), router, {}), ["t1", "t2", "t3"])
    adjusted = DecisionGate(point(temperature=0.3, bias={"a": 9.0, "b": 0.0, "c": 0.0}), router, {})
    assert fit_label_bias(adjusted, ["t1", "t2", "t3"]).offsets == reference.offsets


def test_fit_label_bias_needs_a_usable_text():
    with pytest.raises(ValueError, match="no usable text"):
        fit_label_bias(DecisionGate(point(), logits_router(), {}), ["", "  "])


def test_fit_label_bias_clamps_zero_probabilities():
    gate = DecisionGate(point(), FixedRouter({"a": 1.0, "b": 0.0, "c": 0.0}), {})
    bias = fit_label_bias(gate, ["x"])
    assert bias.offsets["a"] > bias.offsets["b"] == bias.offsets["c"]
    assert all(math.isfinite(v) for v in bias.offsets.values())


def test_fit_temperature_flattens_an_overconfident_router():
    # Always 0.9 on its top label, right only half of the time: T > 1 is better.
    router = FixedRouter(fn=lambda text: {"a": 0.9, "b": 0.05, "c": 0.05})
    gate = DecisionGate(point(), router, {})
    samples = [LabeledSample(f"t{i}", "a" if i % 2 else "b") for i in range(10)]
    fit = fit_temperature(gate, samples)
    assert fit.temperature > 1.0 and fit.nll < fit.nll_at_1 and fit.samples == 10


def test_fit_temperature_sharpens_an_underconfident_router():
    router = FixedRouter(fn=lambda text: {"a": 0.4, "b": 0.3, "c": 0.3})
    gate = DecisionGate(point(), router, {})
    fit = fit_temperature(gate, [LabeledSample(f"t{i}", "a") for i in range(5)])
    assert fit.temperature == 0.1


def test_fit_temperature_errors():
    gate = DecisionGate(point(), logits_router(), {})
    with pytest.raises(ValueError, match="grid"):
        fit_temperature(gate, [LabeledSample("t1", "a")], grid=())
    with pytest.raises(ValueError, match="unknown"):
        fit_temperature(gate, [LabeledSample("t1", "z")])
    with pytest.raises(ValueError, match="usable"):
        fit_temperature(gate, [LabeledSample("", "a")])


def test_calibration_measures_the_adjusted_probabilities():
    router = FixedRouter({"a": 0.5, "b": 0.3, "c": 0.2})
    samples = [LabeledSample("x", "a")]
    plain = sweep_tau(DecisionGate(point(), router, {}), samples, taus=(0.6,))
    sharp = sweep_tau(DecisionGate(point(temperature=0.5), router, {}), samples, taus=(0.6,))
    assert plain[0].coverage == 0.0 and sharp[0].coverage == 1.0


def test_load_texts(tmp_path):
    path = tmp_path / "t.jsonl"
    path.write_text('{"text": "un"}\n\n{"text": "deux", "label": "x"}\n', encoding="utf-8")
    assert load_texts(path) == ["un", "deux"]
    path.write_text('{"label": "x"}\n', encoding="utf-8")
    with pytest.raises(ValueError, match=":1: invalid line"):
        load_texts(path)


# -- configuration ---------------------------------------------------------------------


def test_configuration_keys(tmp_path):
    config = base_config()
    assert load_config(config).points[0].temperature == 1.0
    assert dict(load_config(config).points[0].bias) == {}
    config["routing"]["temperature"] = 0.5
    config["routing"]["bias"] = {"auto": 0.25, "manuel": -0.25}
    loaded = load_config(config).points[0]
    assert loaded.temperature == 0.5 and dict(loaded.bias) == {"auto": 0.25, "manuel": -0.25}


@pytest.mark.parametrize(
    ("key", "value", "match"),
    [
        ("temperature", 0, r"routing\.tri\.temperature"),
        ("temperature", "hot", r"routing\.tri\.temperature"),
        ("bias", {"auto": 1}, r"routing\.tri\.bias: missing labels \['manuel'\]"),
        ("bias", {"auto": 1, "manuel": "x"}, r"routing\.tri\.bias\.manuel"),
        ("bias", 3, r"routing\.tri\.bias"),
        ("bias", "absent.json", "unreadable label bias file"),
    ],
)
def test_configuration_errors(key, value, match, tmp_path):
    config = base_config()
    config["routing"][key] = value
    with pytest.raises(ConfigError, match=match):
        load_config(config, base_dir=tmp_path)


def test_bias_file_is_resolved_and_fingerprinted(tmp_path):
    config = base_config()
    plain = load_config(config, base_dir=tmp_path).fingerprint
    LabelBias({"auto": 0.1, "manuel": -0.1}, point="tri").save(tmp_path / "b.json")
    config["routing"]["bias"] = "b.json"
    first = load_config(config, base_dir=tmp_path)
    assert dict(first.points[0].bias) == {"auto": 0.1, "manuel": -0.1}
    LabelBias({"auto": 0.2, "manuel": -0.2}, point="tri").save(tmp_path / "b.json")
    second = load_config(config, base_dir=tmp_path)
    assert len({plain, first.fingerprint, second.fingerprint}) == 3


def test_bias_file_of_another_point_is_refused(tmp_path):
    LabelBias({"auto": 0.1, "manuel": -0.1}, point="other").save(tmp_path / "b.json")
    config = base_config()
    config["routing"]["bias"] = str(tmp_path / "b.json")
    with pytest.raises(ConfigError, match="fitted for point 'other'"):
        load_config(config)


def test_fingerprint_without_bias_is_unchanged_by_0_5():
    # Value computed by 0.4.2 for the same configuration: no new key in the payload.
    from petri_decide.audit.hashing import stable_hash

    config = base_config()
    assert load_config(config).fingerprint == stable_hash({"config": config, "conformal": {}})


# -- CLI -------------------------------------------------------------------------------


def call(*args):
    out, err = io.StringIO(), io.StringIO()
    code = main([str(a) for a in args], out=out, err=err)
    return code, out.getvalue(), err.getvalue()


def test_cli_fit_bias(tmp_path):
    target = tmp_path / "bias.json"
    code, out, _ = call("fit-bias", TEMPLATE, EXAMPLES / "labeled.jsonl", "--out", target)
    assert code == 0 and "bias:" in out and target.exists()
    bias = LabelBias.load(target)
    assert bias.point == "tri" and bias.samples > 0
    config = load_yaml(TEMPLATE)
    config["routing"]["bias"] = str(target)
    workflow = tmp_path / "w.yaml"
    workflow.write_text(yaml.safe_dump(config, allow_unicode=True), encoding="utf-8")
    assert dict(load_config(workflow).points[0].bias) == dict(bias.offsets)

    code, out, _ = call("fit-bias", TEMPLATE, EXAMPLES / "labeled.jsonl", "--out", target, "--json")
    payload = json.loads(out)
    assert code == 0 and payload["point"] == "tri" and payload["ignored"] == 0
    assert call("fit-bias", TEMPLATE, EXAMPLES / "labeled.jsonl", "--point", "nope")[0] == 2


def test_cli_fit_bias_reports_ignored_inputs(tmp_path):
    texts = tmp_path / "t.jsonl"
    texts.write_text('{"text": "Résume la note."}\n{"text": "  "}\n', encoding="utf-8")
    code, out, _ = call("fit-bias", TEMPLATE, texts, "--out", tmp_path / "b.json")
    assert code == 0 and "1 malformed input(s) ignored" in out


def test_cli_calibrate_fit_temperature():
    code, out, _ = call("calibrate", TEMPLATE, EXAMPLES / "labeled.jsonl", "--fit-temperature")
    assert code == 0 and "temperature:" in out
    code, out, _ = call(
        "calibrate", TEMPLATE, EXAMPLES / "labeled.jsonl", "--fit-temperature", "--json"
    )
    payload = json.loads(out)
    assert code == 0 and payload["point"] == "tri" and 0.1 <= payload["temperature"] <= 3.0
    assert payload["nll"] <= payload["nll_at_1"]


def test_replace_keeps_the_point_valid():
    adjusted = replace(point(), temperature=2.0)
    assert (
        DecisionGate(adjusted, logits_router(), {}).raw_probabilities("t1")["a"]
        < softmax([2.0, 1.5, -1.0])[0]
    )
