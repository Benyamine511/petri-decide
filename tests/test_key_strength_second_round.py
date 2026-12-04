"""Second round of 0.6.0 (SecOps I8): trivial audit keys are refused.

The estimate of the first round of 0.6.0 (length x Shannon entropy per character) refused ``kkkk...`` and
``abab...`` but accepted the alphabet, keyboard rows, ``0123...`` and ``password...``.
"""

import secrets

import pytest

from helpers import TEMPLATE
from petri_decide import ConfigError, Orchestrator
from petri_decide.audit.chain import MIN_KEY_BITS, estimated_key_bits, resolve_audit_key

TRIVIAL = [
    "abcdefghijklmnopqrstuvwxyzabcdef",  # alphabet
    "ABCDEFGHIJKLMNOPQRSTUVWXYZ012345",
    "zyxwvutsrqponmlkjihgfedcba987654",  # reversed
    "azertyuiopqsdfghjklmwxcvbn123456",  # AZERTY rows
    "qwertyuiopasdfghjklzxcvbnm123456",  # QWERTY rows
    "01234567890123456789012345678901",  # digits
    "passwordpasswordpasswordpassword",
    "Password123456789Password123456789",
    "motdepasse-motdepasse-2024-2025",
    "Xy7#Xy7#Xy7#Xy7#Xy7#Xy7#Xy7#Xy7#",  # repeated block
    "kkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkk",
]


@pytest.mark.parametrize("key", TRIVIAL)
def test_trivial_key_is_refused(key):
    assert estimated_key_bits(key) < MIN_KEY_BITS
    with pytest.raises(ConfigError, match="too weak") as raised:
        resolve_audit_key(key, None)
    assert key not in str(raised.value)
    with pytest.raises(ConfigError, match="too weak"):
        Orchestrator(TEMPLATE, audit_key=key)


@pytest.mark.parametrize("make", [lambda: secrets.token_urlsafe(32), lambda: secrets.token_hex(32)])
def test_random_keys_are_accepted(make):
    for _ in range(50):
        key = make()
        assert estimated_key_bits(key) >= 128
        assert resolve_audit_key(key, None) is not None


def test_message_explains_the_patterns_and_never_shows_minus_zero():
    with pytest.raises(ConfigError, match="too weak") as raised:
        resolve_audit_key("k" * 32, None)
    message = str(raised.value)
    assert "-0" not in message
    assert "sequence" in message and "keyboard" in message and "common word" in message
    assert estimated_key_bits("k" * 32) >= 0.0
