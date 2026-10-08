"""Phase 4 (A6) : descriptions de labels du workflow de référence adaptées à GLiNER.

Mesures locales (docs/calibration.md) : une courte liste de noms dans la langue des
demandes l'emporte sur une phrase, des verbes ou l'anglais ; ce test garde ce style et la
cohérence entre le modèle, le guide et le routeur par défaut.
"""

from __future__ import annotations

from helpers import ROOT, TEMPLATE, load_yaml


def _labels():
    return load_yaml(TEMPLATE)["routing"]["labels"]


def test_every_label_has_a_short_noun_list_description():
    for name, label in _labels().items():
        description = label["description"]
        assert description and len(description) <= 70, name
        assert ":" not in description and "." not in description, name  # pas de phrase
        assert "," in description or " ou " in description, name  # une liste


def test_descriptions_are_the_measured_ones():
    descriptions = {name: label["description"] for name, label in _labels().items()}
    assert descriptions == {
        "simple": "résumé, traduction, reformulation ou extraction simple",
        "complexe": "comparaison, analyse, diagnostic ou recommandation argumentée",
        "humain": "plainte, litige, urgence, sujet sensible ou hors périmètre",
    }
    guide = (ROOT / "docs" / "calibration.md").read_text(encoding="utf-8")
    assert "courte liste de **noms**" in guide and "calibrate" in guide


def test_template_points_to_the_guide_and_keeps_the_keyword_router():
    text = TEMPLATE.read_text(encoding="utf-8")
    assert "docs/calibration.md" in text and "--target-accuracy" in text
    assert load_yaml(TEMPLATE)["routing"]["router"]["type"] == "keyword"
