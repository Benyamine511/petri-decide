"""The ``pii`` detector on text written by and for agents (requests, tool outputs, logs).

Red on 0.6.0 (measured on generated corpora, 500 texts per form): a site named after an
everyday word ("the price at amazon.fr", "les prix chez darty.com", "a point of sale")
was read as an e-mail address 100 % of the time, and a ``YYYY-MM-DD HH:MM:SS`` timestamp
as a phone number 77 % of the time. Through the egress guard, a tool log or a web result
then blocked the next LLM step.

Rules checked:

* an everyday word used as "@" (``at``, ``chez``, without brackets) makes an e-mail only
  with independent evidence: an address-like local part (``.``, ``_``, a digit), a domain
  whose dots are written out too (``dot``, ``point``) with a common top-level domain, or
  an e-mail word just before (``mail``, ``courriel``...);
* a well-formed calendar date, with or without its time, that no other digit group
  touches is a timestamp, never a phone or card number.
"""

from __future__ import annotations

import pytest

from petri_decide.routing.detectors import detect_pii

AGENT_TEXT = {
    "price_at_site": "Check the price of this item at amazon.fr and compare it.",
    "reviews_at_site": "Find reviews for the restaurant at lafourchette.com.",
    "team_at_site": "Is the team working at magicform.ai hiring?",
    "store_at_subdomain": "Audit the SEO of my online store located at shop.example.com.",
    "prix_chez_sites": "Compare les prix chez darty.com et fnac.com.",
    "achat_chez_site": "J'ai commandé chez boulanger.fr la semaine dernière.",
    "point_of_sale": "I paid at a point of sale terminal but the payment failed.",
    "sql_timestamp_log": "[2024-05-16 22:55:09] INFO tool=search status=ok latency=310ms",
    "timestamp_with_fraction": "2025-11-03 08:14:27,512 WARNING retry=2",
    "timestamp_french_words": "Commande n° 43401050 expédiée le 2003-05-16 à 22:55:09.",
    "timestamp_minutes": "started_at=2007-06-12 08:31 run=4",
    "day_first_datetime": "Synchronisé le 16/05/2024 22:55:09.",
    "timestamp_offset": "updated 2024-05-16 22:55:09+01:00 by the scheduler",
    "two_timestamps": "from 2024-05-16 22:55:09 to 2024-05-17 06:12:34",
    "timestamp_columns": "2024-05-16 22:55:09 2024-05-16 23:01:12 ok",
    "dotted_date_time": "Mise à jour : 16.05.2024 22:55:09",
}

STILL_PERSONAL = {
    # Obfuscated e-mails: unambiguous separators, or an everyday word with evidence.
    "bracketed_at": "jean (at) exemple.fr",
    "bracketed_at_dot": "jean[at]exemple[dot]fr",
    "arobase_point": "jean arobase exemple point fr",
    "at_sign_words": "jean.dupont at sign exemple dot com",
    "bare_at_spelled_dots": "jean at exemple dot com",
    "bare_at_address_like": "jean.dupont at exemple.fr",
    "bare_at_digit_local": "jdupont75 at gmail.com",
    "bare_at_after_mail_word": "Mon mail : jean at exemple.fr",
    "bare_at_after_email_word": "email me, john at example.com",
    "chez_spelled_dots": "jean chez exemple point fr",
    "chez_address_like": "jean.dupont chez exemple point bzh",
    "chez_underscore_any_tld": "marie_curie chez labo point science",
    "plain_email": "Écrivez à jean@exemple.fr",
    # Phones next to, or disguised as, dates and times.
    "phone_after_date": "Le 2024-05-16, rappeler le 06 12 34 56 78.",
    "phone_colons": "06:12:34:56:78",
    "phone_as_time_pair": "06:12:34 56:78",
    "date_then_digit_groups": "2024-06-12 34:56:78",
    "datetime_then_group": "2024-05-06 12:34:56 78",
    "phone_before_date": "06 12 34 56 78 2024-05-16",
}


@pytest.mark.parametrize("text", AGENT_TEXT.values(), ids=AGENT_TEXT.keys())
def test_agent_text_is_not_personal_data(text):
    assert not detect_pii(text)


@pytest.mark.parametrize("text", STILL_PERSONAL.values(), ids=STILL_PERSONAL.keys())
def test_personal_data_is_still_detected(text):
    assert detect_pii(text)
