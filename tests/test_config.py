"""Chargement et validation stricte de la configuration."""

import json

import pytest

from helpers import TEMPLATE, base_config, load_yaml
from petri_decide import ConfigError, Orchestrator, load_config
from petri_decide.config import read_config_file
from petri_decide.net import Kind


def test_loads_yaml_json_and_dict(tmp_path):
    from_yaml = load_config(TEMPLATE)
    json_path = tmp_path / "w.json"
    json_path.write_text(json.dumps(load_yaml(TEMPLATE)))
    from_json = load_config(json_path)
    from_dict = load_config(load_yaml(TEMPLATE))
    assert from_yaml.fingerprint == from_json.fingerprint == from_dict.fingerprint
    assert from_json.base_dir == tmp_path


def test_roles_are_inferred():
    net = load_config(TEMPLATE).net
    kinds = {name: t.kind for name, t in net.transitions.items()}
    assert kinds["route_llm"] is Kind.ROUTE
    assert kinds["run_llm"] is Kind.EXECUTE
    assert kinds["llm_failed"] is Kind.ALTERNATIVE
    assert kinds["approve"] is Kind.APPROVE and net.transitions["approve"].reject == "reject"
    assert kinds["reject"] is Kind.REJECT
    assert kinds["relaunch"] is Kind.PLAIN
    assert net.transitions["run_llm"].max_calls == 1


@pytest.mark.parametrize(
    ("path", "content", "message"),
    [
        ("w.toml", "x", "extension"),
        ("w.json", "{", "invalid JSON"),
        ("w.yaml", "a: [", "invalid YAML"),
        ("w.json", "[1]", "root must be an object"),
    ],
)
def test_file_errors(tmp_path, path, content, message):
    target = tmp_path / path
    target.write_text(content)
    with pytest.raises(ConfigError, match=message):
        read_config_file(target)


def test_missing_file():
    with pytest.raises(ConfigError, match="not found"):
        load_config("absent.yaml")


def _mutate(fn):
    cfg = base_config()
    fn(cfg)
    return cfg


def _t(cfg):
    return cfg["net"]["transitions"]


@pytest.mark.parametrize(
    ("mutation", "message"),
    [
        (lambda c: c.update(extra=1), "unknown key\\(s\\) \\['extra'\\]"),
        (lambda c: _t(c)["execute"].update(on_failur="x"), "on_failur"),
        (lambda c: c["net"]["places"].append("work"), "duplicate"),
        (lambda c: c["net"].update(places=[]), "at least one place"),
        (lambda c: c["net"].update(terminal=[]), "terminal place"),
        (lambda c: c["net"].update(terminal=["nowhere"]), "unknown"),
        (lambda c: _t(c)["go"].update(pre={}), "at least one input place"),
        (lambda c: _t(c)["go"].update(pre={"nowhere": 1}), "unknown place"),
        (lambda c: _t(c)["go"].update(pre={"request": 0}), "≥ 1"),
        (lambda c: _t(c)["go"].update(pre={"request": True}), "integer expected"),
        (lambda c: c["net"].update(transitions={}), "at least one transition"),
        (lambda c: _t(c).update({"bad name": {"pre": {"request": 1}}}), "invalid identifier"),
        (
            lambda c: _t(c).update(drain={"pre": {"done": 1}}),
            "terminal place cannot be consumed",
        ),
        (lambda c: c["routing"].pop("fallback"), "fallback: required"),
        (lambda c: c["routing"].update(fallback="nope"), "unknown transition"),
        (lambda c: c["routing"].update(source="nowhere"), "unknown place"),
        (lambda c: c["routing"].update(source="done"), "terminal place"),
        (lambda c: c["routing"].update(tau=1.5), "\\[0, 1\\]"),
        (lambda c: c["routing"].update(labels={}), "at least one label"),
        (lambda c: c["routing"]["labels"]["auto"].update(transition="nope"), "unknown transition"),
        (lambda c: c["routing"]["labels"]["auto"].update(description="a (b)"), "forbidden"),
        (lambda c: c["routing"]["labels"]["auto"].update(colour=1), "colour"),
        (
            lambda c: c["routing"].update(constraints=[{"when": "pii", "forbid": ["nope"]}]),
            "forbid",
        ),
        (
            lambda c: c["routing"].update(constraints=[{"when": "x", "forbid": ["auto"]}]),
            "detectors",
        ),
        (
            lambda c: c["routing"].update(
                constraints=[{"when": "pii", "forbid": ["auto"], "redirect": "z"}]
            ),
            "redirect",
        ),
        (
            lambda c: c["routing"].update(examples=[{"text": "a", "expect": "nope"}]),
            "unknown label",
        ),
        (lambda c: _t(c)["go"].update(pre={"work": 1}), "must consume 1 token"),
        (lambda c: _t(c)["to_review"].update(pre={"request": 1, "work": 1}), "exactly"),
        (lambda c: _t(c)["go"].update(executor="worker"), "route or an outcome"),
        (lambda c: _t(c)["execute_failed"].update(pre={"review": 1}), "same pre"),
        (lambda c: _t(c)["execute"].update(on_failure="execute"), "its own outcome"),
        (lambda c: _t(c)["execute"].update(on_failure="ghost"), "unknown transition"),
        (lambda c: _t(c)["approve"].update(store="x"), "reserved for transitions with executor"),
        (lambda c: _t(c)["reject"].update(human="maybe"), "'approve' or 'reject'"),
        (lambda c: _t(c).pop("reject"), "exactly one approve and one reject transition"),
        (
            lambda c: _t(c)["go"].update(reviewer="x"),
            "route or an outcome|reserved for human transitions",
        ),
        (lambda c: _t(c)["execute"].update(human="approve"), "mutually exclusive"),
        (lambda c: c.update(human={"type": "approve_all"}, humans={}), "mutually exclusive"),
        (lambda c: c["net"].update(budgets=[{"pool": "work", "used": "work"}]), "distinct"),
        (lambda c: c["net"].update(max_fires=0), "≥ 1"),
        (lambda c: c["net"].update(parallel="oui"), "boolean"),
        (lambda c: c["routing"].update(conformal="absent.json"), "unreadable calibration"),
    ],
)
def test_invalid_configurations(mutation, message):
    with pytest.raises(ConfigError, match=message):
        load_config(_mutate(mutation))


def test_route_owned_by_two_points_is_rejected():
    cfg = base_config()
    cfg["net"]["places"].append("second")
    cfg["net"]["transitions"]["go"]["pre"] = {"request": 1}
    cfg["routing"] = [
        cfg["routing"],
        {
            "name": "autre",
            "source": "second",
            "fallback": "go",
            "labels": {"x": {"transition": "go"}},
        },
    ]
    with pytest.raises(ConfigError, match="two points|must consume|exactly"):
        load_config(cfg)


def test_duplicate_point_names_and_sources():
    cfg = base_config()
    cfg["routing"] = [cfg["routing"], dict(cfg["routing"])]
    with pytest.raises(ConfigError, match="duplicate|two points"):
        load_config(cfg)


def test_orchestrator_level_checks():
    cfg = base_config()
    cfg["executors"] = {}
    with pytest.raises(ConfigError, match="not defined"):
        Orchestrator(cfg)
    with pytest.raises(ConfigError, match="not referenced"):
        Orchestrator(base_config(), executors={"worker": lambda t: 1, "extra": lambda t: 2})
    with pytest.raises(ConfigError, match="callable"):
        Orchestrator(base_config(), executors={"worker": 42})
    bad_type = base_config()
    bad_type["executors"]["worker"] = {"type": "magic"}
    with pytest.raises(ConfigError, match="unknown"):
        Orchestrator(bad_type)
