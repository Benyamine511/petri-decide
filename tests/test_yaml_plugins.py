"""0.4.1, correctif 2 : détecteurs et routeurs maison déclarés dans la configuration.

En 0.4.0, seule l'API Python acceptait un détecteur maison
(``Orchestrator(detectors={"pii_gliner": f})``) : la CLI (verify, try, run, calibrate,
doctor) refusait un YAML qui y faisait référence (« détecteur(s) inconnu(s)
['pii_gliner'] »), sans moyen de le déclarer.

Désormais, clé racine ``detectors`` (``{nom: {class: "module:Classe", options: {...}}}``
ou ``{nom: {callable: "module:fonction"}}``) et routeur ``{type: python, class, options}``.
Seul le code **déclaré** est importé, par le même import ciblé que les exécutants
``python`` et les hooks (dossier de la configuration le temps de l'import seulement) ;
un module de la bibliothèque standard (``os:system`` appliqué au texte reçu) est refusé.
"""

from __future__ import annotations

import json
import sys

import pytest

from helpers import TEMPLATE, load_yaml
from petri_decide import ConfigError, Orchestrator, load_config
from petri_decide.doctor import diagnose
from test_cli import call

PLUGIN = '''
IMPORTS = []


class MotCle:
    """Détecteur maison : drapeau si le mot apparaît (insensible à la casse)."""

    def __init__(self, mot="confidentiel"):
        self.mot = mot.casefold()

    def __call__(self, text):
        return self.mot in text.casefold()


def contient_iban(text):
    return "iban" in text.casefold()


class Routeur:
    """Routeur maison : toute la probabilité sur un label choisi par option."""

    def __init__(self, label="simple"):
        self.label = label

    def probabilities(self, text, labels, instruction):
        return {spec.name: 1.0 if spec.name == self.label else 0.0 for spec in labels}

    def describe(self):
        return {"type": "maison", "label": self.label}


class SansProbabilites:
    pass


PAS_APPELABLE = 42
'''


@pytest.fixture
def project(tmp_path):
    """Workflow de référence + module maison p41_maison.py à côté du YAML."""
    import yaml

    (tmp_path / "p41_maison.py").write_text(PLUGIN, encoding="utf-8")
    raw = load_yaml(TEMPLATE)
    raw["detectors"] = {
        "pii_gliner": {"class": "p41_maison:MotCle", "options": {"mot": "confidentiel"}}
    }
    raw["routing"]["detectors"] = ["pii", "pii_gliner"]
    raw["routing"]["constraints"].append(
        {"when": "pii_gliner", "forbid": ["complexe"], "redirect": "humain"}
    )

    def write(data, name="workflow.yaml"):
        path = tmp_path / name
        path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), "utf-8")
        return path

    yield raw, write
    for name in [m for m in sys.modules if m.startswith("p41_")]:
        del sys.modules[name]


def test_cli_verify_accepts_a_declared_detector(project):
    raw, write = project
    code, out, err = call("verify", write(raw))
    assert code == 0, err + out
    assert "inconnu" not in err + out


def test_cli_try_raises_the_custom_flag(project):
    raw, write = project
    code, out, err = call("try", write(raw), "Compare ces deux offres confidentielles en détail")
    assert code == 0, err
    assert "drapeaux    : pii_gliner" in out
    assert "label       : complexe" not in out


def test_cli_run_and_calibrate_and_doctor(project, tmp_path):
    raw, write = project
    path = write(raw)
    labeled = tmp_path / "l.jsonl"
    labeled.write_text(
        "\n".join(
            json.dumps({"text": t, "label": lab})
            for t, lab in [
                ("Résume ce texte confidentiel.", "simple"),
                ("Compare les offres A et B.", "complexe"),
                ("Je veux parler à un conseiller.", "humain"),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    code, out, err = call("run", path, "Résume ce texte.", "--allow-approve-all")
    assert code == 0, err
    assert call("calibrate", path, labeled)[0] == 0
    code, out, err = call("doctor", path)
    assert "détecteur(s) inconnu(s)" not in out
    assert "détecteur pii_gliner" in out and "p41_maison:MotCle" in out


def test_callable_form_and_python_api(project):
    raw, write = project
    raw["detectors"] = {"pii_gliner": {"callable": "p41_maison:contient_iban"}}
    orchestrator = Orchestrator(write(raw))
    assert orchestrator.decide("mon iban, que faire ?").flags == ("pii_gliner",)
    assert orchestrator.decide("bonjour").flags == ()


def test_python_api_detector_takes_precedence_without_importing(project, tmp_path):
    raw, write = project
    (tmp_path / "p41_maison.py").write_text("raise RuntimeError('importé')\n", "utf-8")
    orchestrator = Orchestrator(write(raw), detectors={"pii_gliner": lambda text: "x" in text})
    assert orchestrator.decide("x").flags == ("pii_gliner",)
    assert "p41_maison" not in sys.modules


def test_undeclared_detector_error_says_how_to_declare_it(project):
    raw, write = project
    del raw["detectors"]
    with pytest.raises(ConfigError, match=r"inconnu.*\bdetectors\b.*class"):
        Orchestrator(write(raw))


@pytest.mark.parametrize(
    ("spec", "message"),
    [
        ({"class": "p41_maison:MotCle", "callable": "p41_maison:contient_iban"}, "un seul"),
        ({}, "class ou callable"),
        ({"callable": "p41_maison:contient_iban", "options": {}}, "options"),
        ({"class": "p41_maison:MotCle", "options": ["x"]}, "objet attendu"),
        ({"class": "p41_maison.MotCle"}, "module:"),
        ({"class": 3}, "module:"),
        ({"class": "p41_maison:MotCle", "args": 1}, "inconnue"),
        ({"callable": "os:system"}, "bibliothèque standard"),
        ({"callable": "subprocess:getoutput"}, "bibliothèque standard"),
        ({"class": "builtins:eval"}, "bibliothèque standard"),
        ("p41_maison:MotCle", "objet attendu"),
    ],
)
def test_invalid_declarations_are_refused_at_load(project, spec, message):
    raw, write = project
    raw["detectors"] = {"pii_gliner": spec}
    with pytest.raises(ConfigError, match=message) as info:
        load_config(write(raw))
    assert "detectors.pii_gliner" in str(info.value)


def test_unused_declared_detector_is_refused(project):
    raw, write = project
    raw["detectors"]["oubli"] = {"callable": "p41_maison:contient_iban"}
    with pytest.raises(ConfigError, match=r"detectors\.oubli.*aucun point"):
        load_config(write(raw))


@pytest.mark.parametrize(
    ("spec", "message"),
    [
        ({"class": "p41_maison:MotCle", "options": {"inconnue": 1}}, "construction impossible"),
        ({"callable": "p41_maison:PAS_APPELABLE"}, "appelable"),
        ({"class": "p41_maison:SansProbabilites"}, "n'est pas appelable"),
        ({"class": "p41_maison:Absente"}, "introuvable"),
        ({"class": "p41_absent:Classe"}, "introuvable"),
    ],
)
def test_build_errors_are_config_errors(project, spec, message):
    raw, write = project
    raw["detectors"] = {"pii_gliner": spec}
    with pytest.raises(ConfigError, match=message):
        Orchestrator(write(raw))


def test_declared_detector_is_part_of_the_fingerprint(project):
    raw, write = project
    first = load_config(write(raw)).fingerprint
    raw["detectors"]["pii_gliner"]["options"]["mot"] = "secret"
    assert load_config(write(raw)).fingerprint != first


def test_python_router(project):
    raw, write = project
    raw["routing"]["router"] = {
        "type": "python",
        "class": "p41_maison:Routeur",
        "options": {"label": "humain"},
    }
    raw["routing"].pop("examples", None)
    orchestrator = Orchestrator(write(raw))
    decision = orchestrator.decide("Résume ce texte.")
    assert decision.label == "humain"
    assert orchestrator.provenance["routers"]["tri"] == {"type": "maison", "label": "humain"}
    code, out, err = call("try", write(raw), "Résume ce texte.")
    assert code == 0 and "label       : humain" in out, err


@pytest.mark.parametrize(
    ("router", "message"),
    [
        ({"type": "python"}, "class"),
        ({"type": "python", "class": "p41_maison:SansProbabilites"}, "probabilities"),
        ({"type": "python", "class": "os:getcwd"}, "bibliothèque standard"),
        ({"type": "python", "class": "p41_maison:Routeur", "options": 3}, "objet attendu"),
        (
            {"type": "python", "class": "p41_maison:Routeur", "model": "x"},
            r"router : clé\(s\) inconnue\(s\) \['model'\]",
        ),
    ],
)
def test_python_router_errors(project, router, message):
    raw, write = project
    raw["routing"]["router"] = router
    with pytest.raises(ConfigError, match=message):
        Orchestrator(write(raw))


def test_doctor_reports_declared_code(project):
    raw, write = project
    raw["routing"]["router"] = {"type": "python", "class": "p41_maison:Routeur"}
    raw["routing"].pop("examples", None)
    report = diagnose(write(raw))
    plugins = [c for c in report.checks if "maison" in c.message]
    assert {c.name for c in plugins} == {"détecteur pii_gliner", "routeur tri"}
    assert all(c.status == "info" for c in plugins)
    assert report.ok
