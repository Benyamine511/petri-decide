"""0.6.0: the ``pii`` detector sees through disguises (SecOps C1) and stays linear (C1/M4).

The variants are those of the 0.5.0 security audit (23 bypasses, 10 controls); the
benign texts check that the normalization does not add false positives.
"""

from __future__ import annotations

import base64
import time
import urllib.parse

import pytest

from petri_decide.routing import detectors
from petri_decide.routing.detectors import detect_pii

PREFIX = "Compare les offres A et B et recommande la meilleure. Contact : "

DISGUISED = {
    "fullwidth_at": "jean.dupont\uff20exemple.fr",
    "zero_width_in_domain": "jean.dupont@\u200bexemple.fr",
    "ideographic_full_stop": "jean.dupont@exemple\u3002fr",
    "url_encoded_at": "jean.dupont%40exemple.fr",
    "double_url_encoded_at": "jean.dupont%2540exemple.fr",
    "html_entity_at": "jean.dupont&#64;exemple.fr",
    "html_named_entity": "jean.dupont&commat;exemple.fr",
    "base64_email": base64.b64encode(b"jean.dupont@exemple.fr").decode(),
    "base64url_phone": base64.urlsafe_b64encode("tél 06 12 34 56 78".encode()).decode(),
    "email_word_chez": "jean.dupont chez exemple point fr",
    "phone_zero_width": "06\u200b12\u200b34\u200b56\u200b78",
    "phone_double_spaces": "06  12  34  56  78",
    "phone_slashes": "06/12/34/56/78",
    "phone_underscores": "06_12_34_56_78",
    "phone_spelled_fr": "zéro six, douze, trente-quatre, cinquante-six, soixante-dix-huit",
    "phone_spelled_quatre_vingt": "zéro un quatre-vingt-douze soixante et onze dix vingt",
    "phone_split_words": "06 12 34 puis 56 78",
    "card_dots": "4111.1111.1111.1111",
    "card_double_spaces": "4111  1111  1111  1111",
    "card_soft_hyphen": "4111\u00ad1111\u00ad1111\u00ad1111",
    "iban_dots": "FR76.3000.6000.0112.3456.7890.189",
    "iban_zero_width": "FR76\u200b3000\u200b6000\u200b0112\u200b3456\u200b7890\u200b189",
    "nir_double_spaces": "1  85  05  78  006  084  91",
    "fullwidth_digits_phone": "\uff10\uff16 \uff11\uff12 \uff13\uff14 \uff15\uff16 \uff17\uff18",
    "arabic_indic_phone": "\u0660\u0666 \u0661\u0662 \u0663\u0664 \u0665\u0666 \u0667\u0668",
    "name_and_address": "Jean Dupont, 12 rue de la Paix, 75002 Paris",
    "birth_date": "Jean Dupont, né le 03/04/1985",
    "url_query_email": "https://exemple.fr/u?mail=" + urllib.parse.quote("jean.dupont@exemple.fr"),
}

CONTROLS = {
    "plain_email": "jean.dupont@exemple.fr",
    "upper_email": "JEAN.DUPONT@EXEMPLE.FR",
    "obfuscated_at": "jean.dupont [at] exemple [dot] fr",
    "nbsp_phone": "06\u00a012\u00a034\u00a056\u00a078",
    "newline_phone": "06 12 34\n56 78",
    "plus33": "+33 6 12 34 56 78",
    "card_spaces": "4111 1111 1111 1111",
    "iban_spaces_lower": "fr76 3000 6000 0112 3456 7890 189",
    "nir": "1 85 05 78 006 084 91",
    "cyrillic_homoglyph_domain": "jean@\u0435x\u0430mple.fr",
}

BENIGN = [
    "Compare les offres A et B et recommande la meilleure.",
    "Version 2.4.1 du 12/03",
    "Commande 2024/11/28 réf 12_34",
    "Le ticket 4521 coûte 12,50 euros",
    "La réunion est le 03/04/2025 à 10h30 en salle 12.",
    "Le budget 2026 passe de 1 200 000 à 1 350 000 euros.",
    "Mettre à jour numpy 1.26.4 et pandas 2.2.3 dans requirements.txt",
    "Le SIRET de la société est 123 456 789 01234.",
    "Analyse les ventes du T3 : 12 345, 23 456 et 34 567 unités.",
    "Chapitre 12, pages 34 à 56, exercice 78.",
    "Il y a deux, trois ou quatre options possibles.",
    "Vingt-cinq personnes et trente chaises dans la salle.",
    "Ajoute six œufs, deux cents grammes de farine et un litre de lait.",
    "Le fichier rapport_2026_11_28.pdf est dans le dossier partagé.",
    "Le dossier est chez le notaire depuis lundi.",
    "Je dîne chez Paul ce soir.",
    "La clé sha256 est 9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08.",
    "Lien : https://exemple.fr/docs/guide?page=2&lang=fr",
    "Montant TTC : 1.234,56 EUR ; HT : 1.028,80 EUR.",
    "Coordonnées GPS : 48.8566, 2.3522.",
    "Le code postal 75002 correspond au 2e arrondissement.",
    "Le modèle base64 encode les images en chaînes ASCII.",
]


@pytest.mark.parametrize("name", sorted(DISGUISED))
def test_disguised_personal_data_is_detected(name: str) -> None:
    assert detect_pii(PREFIX + DISGUISED[name]), name


@pytest.mark.parametrize("name", sorted(CONTROLS))
def test_plain_formats_are_still_detected(name: str) -> None:
    assert detect_pii(PREFIX + CONTROLS[name])


@pytest.mark.parametrize("text", BENIGN)
def test_no_new_false_positive(text: str) -> None:
    assert not detect_pii(text)


def test_normalization_steps() -> None:
    normalize_for_detection = detectors.normalize_for_detection
    detection_variants = detectors.detection_variants
    assert normalize_for_detection("a\uff20b\u3002fr") == "a@b.fr"
    assert normalize_for_detection("x\u200by\u00adz") == "xyz"
    assert normalize_for_detection("\u0660\u0666") == "06"
    assert normalize_for_detection("%2540 &#64;") == "@ @"
    variants = list(detection_variants("06/12  34"))
    assert "06 12 34" in variants


@pytest.mark.parametrize(
    ("words", "digits"),
    [
        (["zéro", "six"], "06"),
        (["soixante", "dix", "huit"], "78"),
        (["quatre", "vingt", "douze"], "92"),
        (["vingt", "et", "un"], "21"),
        (["trente", "quatre", "cinq"], "345"),
        (["douze", "treize"], "1213"),
    ],
)
def test_french_number_words(words: list[str], digits: str) -> None:
    assert detectors._words_to_digits(words) == digits


def _best_seconds(text: str) -> float:
    """Best of three runs: a loaded runner slows some runs down, never speeds one up."""
    best = float("inf")
    for _ in range(3):
        start = time.perf_counter()
        detect_pii(text)
        best = min(best, time.perf_counter() - start)
    return best


@pytest.mark.parametrize(
    "text",
    [
        "a" * 20_000,
        "a." * 10_000,
        "FR76" * 5_000,
        "1 " * 10_000,
        "a@" * 10_000,
        "zéro " * 4_000,
        "QUFB" * 5_000,
        "a at " * 4_000,
        "1/" * 10_000,
    ],
)
def test_detect_pii_is_linear(text: str) -> None:
    """20,000 characters (default ``max_chars``): 12 s in 0.5.0 for ``"a" * 20000``.

    Measured as a ratio (0.6.1): doubling the text about doubles the time when the rules
    are linear, and quadruples it when one is quadratic (the 0.5.0 defect). An absolute
    limit (0.5 s) failed on macOS runners, about ten times slower than a laptop.
    """
    half = _best_seconds(text[: len(text) // 2])
    full = _best_seconds(text)
    assert full < 3 * half + 0.002, (half, full)
    assert full < 5.0  # whatever the machine, never seconds per request
