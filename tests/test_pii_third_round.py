"""Third round of 0.6.0 (SecOps R2-1): general mechanisms, checked on our own variants.

SecOps keeps its set unseen and replays it: the variants below are written by us, one
or more per mechanism, never copied from the review.

* markup removed: HTML tags and comments, RFC 5322 comments in an address;
* escapes decoded: CSS ``\\HH`` (1 to 6 hex digits), and dot look-alikes folded;
* IBAN groups cut by line breaks or by linking words;
* ISO birth dates, multilingual birth keywords;
* numbers written with "mille"/"cent" ("thousand"/"hundred") for cards;
* phone groups separated by single letters.

The false positives of the new SecOps corpus are covered by mechanism too: an article
must be a word ("designs" does not start with "des"), an English street name followed
by an ordinary lowercase word is a noun phrase, and digits glued to two capital letters
(an ISIN, a reference) are not a phone number.
"""

from __future__ import annotations

import pytest

from petri_decide.routing.detectors import detect_pii

MARKUP = [
    'Contact : marie.lefort@<span class="x">societe-demo</span>.com',
    "Contact : marie.lefort@societe<!-- anti-spam -->-demo.com",
    "Écrire à marie.lefort(travail)@societe-demo.com",
    "Tél. <b>06</b> 45 <i>23</i> 11 90",
    "IBAN <td>BE71</td><td>0961</td><td>2345</td><td>6769</td>",
]
ESCAPES = [
    "marie.lefort\\000040societe-demo.com",
    "marie.lefort\\0040 societe-demo.com",
    "marie\\2e lefort\\40 societe-demo\\2e com",
    "marie.lefort@societe-demo\u0387com",
    "marie.lefort@societe-demo\u00b7com",
    "marie.lefort@societe-demo\u30fbcom",
    "marie.lefort@societe-demo\u037eorg",
]
IBAN = [
    "Mon IBAN :\nDE89 3704\n0044 0532\n0130 00",
    "IBAN DE89 3704 0044\r\n0532 0130 00 merci",
    "BE71 0961 ensuite 2345 ensuite 6769",
    "IT60 X054 2811 then 1010 0000 then 0123 456",
    "IBAN DE89 3704 0044 dann 0532 0130 00",
]
BIRTH = [
    "Geburtsdatum: 1979-11-23",
    "date of birth 1979/11/23",
    "née le 1979-11-23 à Lyon",
    "nata il 23/11/1979",
    "data de nascimento: 23.11.1979",
    "DDN 23/11/1979",
    "D.D.N. : 1979-11-23",
    "fecha de nacimiento: 23 de noviembre de 1979",
    "geboren am 23. November 1979",
    "geboren op 23-11-1979",
    "date de naissance 1979.11.23",
]
CARDS = [
    "carte quatre mille neuf cent soixante-dix, mille douze, trois mille quatre cent "
    "cinquante-six, sept mille huit cent deux",
    "card five thousand three hundred ninety-nine, one thousand two hundred thirty-four, "
    "five thousand six hundred seventy-eight, one thousand two hundred",
]
PHONES = [
    "07x45y23z11w90",
    "rappel 06 a 45 b 23 c 11 d 90",
    "06-a-45-b-23-c-11-d-90",
]


@pytest.mark.parametrize("text", MARKUP + ESCAPES + IBAN + BIRTH + CARDS + PHONES)
def test_new_forms_of_covered_classes_are_detected(text):
    assert detect_pii(text)


BENIGN = [
    # streets: everyday noun phrases
    "We read 3 Main Street reviews before choosing.",
    "Read 7 Ocean Drive guides and 2 Park Avenue critiques",
    "Nous avons testé 4 avenue designs et 2 rue designers.",
    "12 boulevard dessins exposés",
    # ISIN and references glued to capitals
    "L'ISIN FR0000131104 est coté à Paris.",
    "ISIN DE0007164600, ticker SAP",
    "Référence AB0612345678 du colis",
    # dates and times that are not birth dates
    "Livraison prévue le 2024-05-12, version 2023-10-01.",
    "Créneaux : 08h30 09h15 10h00 10h45 11h30",
    "Le 1979-11-23 fut un vendredi.",
    # numbers in words
    "deux mille vingt-quatre fut une bonne année, mille mercis",
    "trois mille quatre cents personnes, cinq cents euros",
    # markup and escapes that hide nothing
    "<p>Bonjour</p><!-- commentaire --><b>Merci</b>",
    "content: '\\201C'; color: #333;",
    "Réunion (urgent) à 10h ; salle B",
    "a;b;c et x\u00b7y",
    # letters between digits
    "Format 10x20x30x40 cm, modèle A1B2C3D4",
    "Plan : 1a 2b 3c 4d 5e",
]


@pytest.mark.parametrize("text", BENIGN)
def test_benign_texts_stay_clean(text):
    assert not detect_pii(text)


# -- general rules instead of ad hoc ones (RevueCode round 2) --------------------------


@pytest.mark.parametrize(
    "text",
    [
        "git clone deploy@build.exemple-ci.net:/srv/app.git",  # any user, absolute path
        "remote: ci-bot@forge.exemple.org:equipe/projet.git",
        "Liste : 10 20 30 40 50, puis 100 200 300 400",  # progressions of any length
    ],
)
def test_general_rules_leave_technical_texts_alone(text):
    assert not detect_pii(text)


@pytest.mark.parametrize(
    "text",
    [
        "écrire à marie.lefort@societe-demo.com: merci",  # ":" then a space: an address
        "claire chez societe-demo point nl",  # a country-code domain
    ],
)
def test_general_rules_keep_addresses(text):
    assert detect_pii(text)
