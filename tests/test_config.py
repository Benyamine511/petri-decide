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
        ("w.json", "{", "JSON invalide"),
        ("w.yaml", "a: [", "YAML invalide"),
        ("w.json", "[1]", "racine"),
    ],
)
def test_file_errors(tmp_path, path, content, message):
    target = tmp_path / path
    target.write_text(content)
    with pytest.raises(ConfigError, match=message):
        read_config_file(target)


def test_missing_file():
    with pytest.raises(ConfigError, match="introuvable"):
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
        (lambda c: c.update(extra=1), "clé\\(s\\) inconnue\\(s\\) \\['extra'\\]"),
        (lambda c: _t(c)["execute"].update(on_failur="x"), "on_failur"),
        (lambda c: c["net"]["places"].append("work"), "en double"),
        (lambda c: c["net"].update(places=[]), "au moins une place"),
        (lambda c: c["net"].update(terminal=[]), "place terminale"),
        (lambda c: c["net"].update(terminal=["nowhere"]), "inconnue"),
        (lambda c: _t(c)["go"].update(pre={}), "au moins une place d'entrée"),
        (lambda c: _t(c)["go"].update(pre={"nowhere": 1}), "place inconnue"),
        (lambda c: _t(c)["go"].update(pre={"request": 0}), "≥ 1"),
        (lambda c: _t(c)["go"].update(pre={"request": True}), "entier"),
        (lambda c: c["net"].update(transitions={}), "au moins une transition"),
        (lambda c: _t(c).update({"bad name": {"pre": {"request": 1}}}), "identifiant"),
        (
            lambda c: _t(c).update(drain={"pre": {"done": 1}}),
            "terminale ne peut pas être consommée",
        ),
        (lambda c: c["routing"].pop("fallback"), "fallback : obligatoire"),
        (lambda c: c["routing"].update(fallback="nope"), "transition inconnue"),
        (lambda c: c["routing"].update(source="nowhere"), "place inconnue"),
        (lambda c: c["routing"].update(source="done"), "terminale"),
        (lambda c: c["routing"].update(tau=1.5), "\\[0, 1\\]"),
        (lambda c: c["routing"].update(labels={}), "au moins un label"),
        (lambda c: c["routing"]["labels"]["auto"].update(transition="nope"), "transition inconnue"),
        (lambda c: c["routing"]["labels"]["auto"].update(description="a (b)"), "interdits"),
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
            "label inconnu",
        ),
        (lambda c: _t(c)["go"].update(pre={"work": 1}), "doit consommer 1 jeton"),
        (lambda c: _t(c)["to_review"].update(pre={"request": 1, "work": 1}), "exactement"),
        (lambda c: _t(c)["go"].update(executor="worker"), "route ou une issue"),
        (lambda c: _t(c)["execute_failed"].update(pre={"review": 1}), "même pre"),
        (lambda c: _t(c)["execute"].update(on_failure="execute"), "sa propre issue"),
        (lambda c: _t(c)["execute"].update(on_failure="ghost"), "transition inconnue"),
        (lambda c: _t(c)["approve"].update(store="x"), "réservé aux transitions avec executor"),
        (lambda c: _t(c)["reject"].update(human="maybe"), "'approve' ou 'reject'"),
        (lambda c: _t(c).pop("reject"), "exactement une transition approve et une reject"),
        (
            lambda c: _t(c)["go"].update(reviewer="x"),
            "route ou une issue|réservé aux transitions human",
        ),
        (lambda c: _t(c)["execute"].update(human="approve"), "exclusifs"),
        (lambda c: c.update(human={"type": "approve_all"}, humans={}), "exclusifs"),
        (lambda c: c["net"].update(budgets=[{"pool": "work", "used": "work"}]), "distinctes"),
        (lambda c: c["net"].update(max_fires=0), "≥ 1"),
        (lambda c: c["net"].update(parallel="oui"), "booléen"),
        (lambda c: c["routing"].update(conformal="absent.json"), "calibration illisible"),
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
    with pytest.raises(ConfigError, match="deux points|doit consommer|exactement"):
        load_config(cfg)


def test_duplicate_point_names_and_sources():
    cfg = base_config()
    cfg["routing"] = [cfg["routing"], dict(cfg["routing"])]
    with pytest.raises(ConfigError, match="double|deux points"):
        load_config(cfg)


def test_orchestrator_level_checks():
    cfg = base_config()
    cfg["executors"] = {}
    with pytest.raises(ConfigError, match="non défini"):
        Orchestrator(cfg)
    with pytest.raises(ConfigError, match="non référencé"):
        Orchestrator(base_config(), executors={"worker": lambda t: 1, "extra": lambda t: 2})
    with pytest.raises(ConfigError, match="appelable"):
        Orchestrator(base_config(), executors={"worker": 42})
    bad_type = base_config()
    bad_type["executors"]["worker"] = {"type": "magic"}
    with pytest.raises(ConfigError, match="inconnu"):
        Orchestrator(bad_type)
