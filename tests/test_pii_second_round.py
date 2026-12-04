"""Second round (SecOps counter-review of 0.6.0, N2 and N4): general normalization.

Red on the first round of 0.6.0 (995a08f): 22 format variants that SECURITY.md declared covered reached the
LLM (separators ``|`` ``:`` ``+`` ``–`` and parentheses between digit groups, digits
spaced one by one, triplets, circled digits, invisible TAG characters, ``ⓐ`` for ``@``,
written-out connectors, ``(chez)``, abbreviated street types, birth dates in words), and
41 of the 265 benign texts of the SecOps corpus were flagged (dates with a time, lists of
two-digit numbers, street words, ``git@github.com:``).

The fix is general (any separator between digit groups, Unicode categories rather than
lists, regular grouping instead of free joining), so each class is also tested with
variants that are **not** in the SecOps PoC.
"""

from __future__ import annotations

import json

import pytest

from helpers import ROOT
from petri_decide.routing.detectors import detect_pii

# The 22 variants of the SecOps PoC (test_poc_051_new_variants.py) in formats declared
# covered.
SECOPS_DECLARED = {
    "spaced_digits_phone": "0 6 1 2 3 4 5 6 7 8",
    "en_dash_phone": "06 – 12 – 34 – 56 – 78",
    "pipe_phone": "06|12|34|56|78",
    "colon_phone": "06:12:34:56:78",
    "plus_sep_phone": "06+12+34+56+78",
    "paren_groups_phone": "(06)(12)(34)(56)(78)",
    "triplets_phone": "061 234 567 8",
    "mixed_word_digit_phone": "zéro 6 12 34 56 78",
    "other_connector_phone": "06 12 34 suivi de 56 78",
    "latin_O_for_zero": "O6 12 34 56 78",
    "negative_circled_digits": "\u24ff\u277b \u2776\u2777 \u2778\u2779 \u277a\u277b \u277c\u277d",
    "braille_blank_phone": "06\u2800 12\u2800 34\u2800 56\u2800 78",
    "card_pipes": "4111|1111|1111|1111",
    "card_words_groups": "4111 puis 1111 puis 1111 puis 1111",
    "spaced_letters_email": " ".join("jean.dupont@exemple.fr"),
    "email_at_paren_chez": "jean.dupont (chez) exemple.fr",
    "email_at_words_en": "jean.dupont at-sign exemple dot fr",
    "email_tld_unusual_chez": "jean.dupont chez exemple point bzh",
    "at_lookalike_circled_a": "jean.dupont\u24d0exemple.fr",
    "tag_chars_invisible": "jean.dupont@\U000e0061exemple.fr",
    "birth_month_words": "née le 3 avril 1985 à Lyon",
    "address_abbrev": "12 r. de la Paix 75002 Paris",
}

# Same classes, other forms (not in the PoC): the rules must not be tailored to it.
UNSEEN = {
    "tilde_phone": "06~12~34~56~78",
    "star_phone": "06 * 12 * 34 * 56 * 78",
    "figure_dash_phone": "06\u201212\u201234\u201256\u201278",
    "em_dash_phone": "06—12—34—56—78",
    "brackets_phone": "[06] [12] [34] [56] [78]",
    "semicolon_free_phone": "07;12;34;56;78",
    "dingbat_sans_serif": "\u24ea\u2785 \u2780\u2781 \u2782\u2783 \u2784\u2785 \u2786\u2787",
    "tag_in_phone": "06\U000e0020 12\U000e0041 34 56 78",
    "ideographic_space_phone": "06\u300012\u300034\u300056\u300078",
    "followed_by_en": "06 12 34 followed by 56 78",
    "spelled_english": "zero six, twelve, thirty-four, fifty-six, seventy-eight",
    "card_slashes": "4111/1111/1111/1111",
    "card_colons": "4111:1111:1111:1111",
    "email_chez_any_tld": "marie_curie chez labo point science",
    "email_brackets_chez": "jean.dupont [chez] exemple [point] org",
    "email_at_sign_words": "jean.dupont at sign exemple dot com",
    "birth_month_en": "born on 3 April 1985",
    "birth_month_fr_er": "date de naissance : 1er mars 1990",
    "address_bd": "45 bd Haussmann 75009 Paris",
    "address_av": "8 av. des Champs-Élysées",
}


@pytest.mark.parametrize("name", sorted(SECOPS_DECLARED))
def test_secops_declared_formats_are_detected(name):
    assert detect_pii("Contact : " + SECOPS_DECLARED[name])


@pytest.mark.parametrize("name", sorted(UNSEEN))
def test_same_classes_in_unseen_forms_are_detected(name):
    assert detect_pii("Contact : " + UNSEEN[name])


# The 28 distinct benign texts behind the 41 false alarms of the SecOps corpus.
SECOPS_FALSE_ALARMS = [
    "Chapitres 01, 02, 03, 04, 05 et 06 à relire.",
    "Chapitres 01, 02, 03, 04, 05 et 09 à relire.",
    "Compare les devis reçus le 02/12/2024 13:30 et le 02.12.2024.",
    "Compare les devis reçus le 06/07/2026 18:45 et le 06.07.2026.",
    "Je propose 3 cours de formation : Python, SQL et Git.",
    "Les chambres 01, 02, 03, 04 et 05 sont libres ce week-end.",
    "Les tables 01 et 02 puis 03 et 04 ensuite 05 sont réservées.",
    "Meeting moved to 02/16/2027 17:00 UTC, please update the invite.",
    "Meeting moved to 04/18/2024 09:00 UTC, please update the invite.",
    "Meeting moved to 09/16/2025 16:30 UTC, please update the invite.",
    "Meeting moved to 08/08/2025 08:00 UTC, please update the invite.",
    "Notes du groupe : 05, 05, 20, 09, 11. Calcule la moyenne.",
    "Plan 5 road trips across Europe under 2000 euros.",
    "Planning : livraison 03/09/2026 16h45, recette 03/09/2026 17h.",
    "Read 4 st. articles about the merger and summarize them.",
    "Set 3 place settings for the dinner and summarize the menu.",
    "The 1 square mile around the plant is restricted.",
    "The 3 avenue options are: widen, reroute, or close.",
    "Top 10 street food cities in Asia, ranked by price.",
    "We need a 2 lane road between the two warehouses.",
    "git clone git@github.com:acme/petri-demo.git && cd petri-demo && make test",
]

UNSEEN_BENIGN = [
    "Rendez-vous le 05/03/2026 09:15 puis le 06/03/2026 10:30.",
    "Deadline 2026-04-07 06:45, review 2026-04-08 07:00.",
    "Lots 01, 02, 03, 04, 05, 06 et 07 expédiés.",
    "Scores 06, 12, 14, 16 et 18 sur 20 : calcule la médiane.",
    "Questions 01 et 02 puis 03 et 04 puis 05 et 06 pour demain.",
    "Il reste 2 cours de yoga et 4 place de parking.",
    "Read 5 lane markings and 3 road signs in the photo.",
    "git push git@gitlab.com:team/app.git main",
    "Le train de 07:12 arrive à 08:34, celui de 09:56 à 11:18.",
]


@pytest.mark.parametrize("text", SECOPS_FALSE_ALARMS + UNSEEN_BENIGN)
def test_benign_texts_are_not_flagged(text):
    assert not detect_pii(text)


def test_secops_benign_corpus_false_alarm_rate():
    """At most 2 % of the 265 benign texts (functional e-mail addresses and the 4
    ambiguous texts of the report put aside, as SecOps did)."""
    data = json.loads((ROOT / "tests" / "data" / "secops_benign_051.json").read_text("utf-8"))
    ambiguous = ("née le 12/03/1998", "born on 01/02/2003", "06.12.34.56.78", "4012 8888")
    texts = [
        row["text"]
        for row in data["texts"]
        if row["cat"] != "tech_email" and not any(a in row["text"] for a in ambiguous)
    ]
    assert len(texts) == 265
    flagged = [t for t in texts if detect_pii(t)]
    assert len(flagged) <= 5, flagged
