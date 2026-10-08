"""Phase 3, point 13 : détecteur ``pii`` élargi, sans faux positifs grossiers.

En 0.3.0 : « jean (at) exemple.fr », un IBAN en minuscules, un NIR, « 0033 6… » ou
« +44 20 7946 0958 » passaient inaperçus (r11), et un IBAN à clé fausse était repéré.
"""

from __future__ import annotations

import pytest

from petri_decide.routing import detect_pii

POSITIVES = [
    # e-mails, y compris masqués
    "jean.dupont@exemple.fr",
    "écrire à jean.dupont (at) exemple.fr",
    "jean.dupont [at] exemple.fr",
    "jean.dupont arobase exemple.fr",
    "jean[at]exemple[dot]fr",
    "jean arobase exemple point fr",
    "JEAN.DUPONT (AT) EXEMPLE.FR",
    "jean {at} exemple.com",
    # IBAN (clé mod 97 valide), majuscules / minuscules, groupés ou non
    "FR76 3000 6000 0112 3456 7890 189",
    "fr76 3000 6000 0112 3456 7890 189",
    "FR7630006000011234567890189",
    "iban fr7630006000011234567890189 svp",
    "IBAN : DE89 3704 0044 0532 0130 00 merci",
    "GB82 WEST 1234 5698 7654 32",
    # téléphones français et internationaux
    "06 12 34 56 78",
    "06.12.34.56.78",
    "0612345678",
    "+33 6 12 34 56 78",
    "+33 (0)6 12 34 56 78",
    "0033 6 12 34 56 78",
    "+33612345678",
    "+44 20 7946 0958",
    "+1 415 555 2671",
    "+49 30 1234567",
    "0044 20 7946 0958",
    # NIR à clé valide, y compris Corse
    "NIR 1 85 05 78 006 084 91",
    "185057800608491",
    "2 69 05 2A 004 018 22",
    # cartes bancaires, clé de Luhn
    "carte 4111 1111 1111 1111",
    "4111-1111-1111-1111",
]

NEGATIVES = [
    "Bonjour",
    "Commande 12345",
    "Le 12/03/2024",
    "le 25 12 2024",
    "total : 2 450,00 € le 03/04/2025 à 14h30",
    "1 000 000 €",
    "0,06 % de 12 345 678",
    "version 3.12.1",
    "ISO 9001:2015",
    "Article L. 123-4 du code",
    "ordre n°20240315-0042",
    "tél. interne 1234",
    "score +12 points",
    "+3 points",
    "carte 4111 1111 1111 1112",  # Luhn faux
    "SIRET 732 829 320 00074",  # entreprise, pas une carte
    "FR76 3000 6000 0112 3456 7890 188",  # clé IBAN fausse
    "réf. AB12 CDEF GHIJ KLMN",
    "NIR 1 85 05 78 006 084 36",  # clé NIR fausse
    "rendez-vous (at) 10h",
    "le point de vue de Jean",
    "je suis at home",
    "Python 3.12 @ home",
    "@jean_dupont sur X",
]


@pytest.mark.parametrize("text", POSITIVES)
def test_pii_is_detected(text):
    assert detect_pii(text)


@pytest.mark.parametrize("text", NEGATIVES)
def test_no_gross_false_positive(text):
    assert not detect_pii(text)
