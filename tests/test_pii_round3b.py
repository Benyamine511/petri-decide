"""0.6.0, round 3b (SecOps R3-C, R3-D): forms of covered formats, with general mechanisms.

The variants below were written for these tests (SecOps' own sets stay unseen and are
replayed by SecOps). Each block names the general mechanism it checks:

* French phone without its leading 0: the 1-2-2-2-2 grouping of a mobile (6 or 7), or
  nine digits after a phone word (``tél``, ``phone``, ``mobile``...), also when the
  data stores it as an integer or a float;
* enclosing combining marks (Unicode category Me, the keycap U+20E3) removed, the
  two-dot leader and the combining dot below read as dots;
* ``\\u{40}`` escapes and three-digit octal escapes (``\\100``) decoded;
* an e-mail with spaces around the ``@`` and around a dot surrounded by spaces;
* a NIR whose key is introduced by ``clé``/``key``;
* numbers in words without the leading ``zéro``, and the Belgian and Swiss tens
  (``septante``, ``huitante``, ``octante``, ``nonante``).

False alarms (SecOps R3-D and my own): a 13-digit number passing the EAN-13 barcode
check is not a card, even when it passes Luhn; hexadecimal identifiers (UUID,
hashes) are not "digits separated by letters"; an international number whose national
part starts with 00 is a reference, not a phone.
"""

from __future__ import annotations

import hashlib
import random
import uuid
from pathlib import Path

import pytest

from petri_decide.execution.egress import serialize_data
from petri_decide.routing.detectors import detect_pii

ROOT = Path(__file__).resolve().parents[1]


def _nir(base: str) -> str:
    return f"{97 - int(base.replace(' ', '')) % 97:02d}"


NIR_BASE = "2 91 07 69 381 214"
NIR_KEY = _nir(NIR_BASE)

PHONES_WITHOUT_ZERO = [
    "joignable au 7 61 42 85 39 en semaine",
    "mobile 6.47.20.93.18",
    "portable : 6-83-51-27-04",
    "Tél. 761428539",
    "phone: 647209318 (après 18 h)",
    "WhatsApp +33 6 47 20 93 18",  # control: already covered
]
KEYCAPS = [
    "0\ufe0f\u20e36\ufe0f\u20e3 4\ufe0f\u20e37\ufe0f\u20e3 2\ufe0f\u20e30\ufe0f\u20e3 "
    "9\ufe0f\u20e33\ufe0f\u20e3 1\ufe0f\u20e38\ufe0f\u20e3",
    "0\u20e37\u20e36\u20e31\u20e34\u20e32\u20e38\u20e35\u20e33\u20e39\u20e3",
]
DOTS = [
    "écrire à c.martin@domaine-test\u2025org",
    "écrire à c.martin@domaine-test\u0323org",
]
ESCAPES = [
    "contact: c.martin\\u{40}domaine-test.org",
    "contact: c.martin\\u{0040}domaine-test.org",
    "contact: c.martin\\100domaine-test.org",
    "printf 'p.durand\\100societe-demo\\056com'",
]
SPACED_EMAILS = [
    "c.martin @ domaine-test . org",
    "paul.durand  @  societe-demo . com merci",
    "c.martin@domaine-test . org",
]
NIRS = [
    f"NIR {NIR_BASE} clé {NIR_KEY}",
    f"sécu {NIR_BASE} clé : {NIR_KEY}",
    f"n° SS {NIR_BASE.replace(' ', '')} cle {NIR_KEY}",
    f"social security {NIR_BASE} key {NIR_KEY}",
]
WORDS = [
    "rappelez le six quarante-sept vingt quatre-vingt-treize dix-huit",
    "sept soixante et un quarante-deux quatre-vingt-cinq trente-neuf",
    "zéro six quarante-sept vingt nonante-trois dix-huit",
    "zéro sept septante-six cinquante-quatre trente-deux dix",
    "zéro six huitante-sept vingt nonante-trois dix-huit",
    "zéro six octante-sept vingt nonante-trois dix-huit",
]
COVERED = PHONES_WITHOUT_ZERO + KEYCAPS + DOTS + ESCAPES + SPACED_EMAILS + NIRS + WORDS


@pytest.mark.parametrize("text", COVERED)
def test_new_forms_of_covered_formats_are_flagged(text):
    assert detect_pii(text) is True


@pytest.mark.parametrize("value", [761428539, 647209318.0, "761428539"])
def test_a_phone_stored_as_a_number_in_the_data_is_flagged(value):
    assert detect_pii(serialize_data({"tel": value})) is True
    assert detect_pii(serialize_data({"client": {"mobile": value}})) is True


def _luhn(code: str) -> bool:
    total = 0
    for index, char in enumerate(reversed(code)):
        value = int(char) * (2 if index % 2 else 1)
        total += value - 9 if value > 9 else value
    return total % 10 == 0


def _ean13(body: str) -> str:
    total = sum(int(c) * (3 if i % 2 else 1) for i, c in enumerate(body))
    return body + str((10 - total % 10) % 10)


# A valid EAN-13 barcode (French prefix 376) that also passes Luhn.
EAN_PASSING_LUHN = next(
    code for code in (_ean13(f"376{n:09d}") for n in range(1000, 100000, 7)) if _luhn(code)
)

BENIGN = [
    f"Code EAN {EAN_PASSING_LUHN} au rayon 4",
    "Lot ART_0021_0043_0065 en stock",
    "Référence 0033 0045 0067 0089",
    "Rendez-vous @ la gare. Il fait beau . Fr",
    "notes : 5 10 15 20 25",
    "Commande 761428539 expédiée",  # nine digits without a phone word: an order number
    "Chapitre six, page quarante-sept",
    "regex: \\d{3}\\100",
    "Le compteur affiche 6 47 20 93",
    "Il a fini sept-cent-soixante-et-unième sur 900",
]


@pytest.mark.parametrize("text", BENIGN)
def test_benign_look_alikes_are_not_flagged(text):
    assert detect_pii(text) is False


def test_hexadecimal_identifiers_are_not_flagged():
    rnd = random.Random(3)
    uuids = [str(uuid.UUID(int=rnd.getrandbits(128), version=4)) for _ in range(1500)]
    hashes = [hashlib.sha256(str(i).encode()).hexdigest() for i in range(1500)]
    assert [x for x in uuids + hashes if detect_pii(x)] == []


def test_security_lists_the_remaining_forms_exactly():
    text = (ROOT / "SECURITY.md").read_text(encoding="utf-8")
    for form in (
        "MAC address",
        "VIN",
        "tax number",
        "GPS coordinates",
        "`Né(e) en`",
        "birthday",
        "quoted local part",
        "domain literal",
        "emoji",
        "items of a list",
        "IBAN written in words",
        "without a phone word",
    ):
        assert form in text, form
    assert "category Me" in text
    assert "septante" in text and "without the leading `zéro`" in text
