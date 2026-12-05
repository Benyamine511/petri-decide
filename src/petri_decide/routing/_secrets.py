"""Built-in ``secret`` detector (0.7.0): credentials in a known format.

Only formats that a credential issuer documents are recognized (no entropy guess, which
flags hashes and identifiers): private keys in PEM, cloud and SaaS access keys and
tokens, JSON Web Tokens, and an assignment of a long mixed value to a key, password or
token name. A secret in another format is not seen: declare your own detector for it.
"""

from __future__ import annotations

import re

__all__ = ["detect_secret"]

_SECRET = re.compile(
    "|".join(
        (
            r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |ENCRYPTED |PGP )?PRIVATE KEY(?: BLOCK)?-----",
            r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b",  # AWS access key identifiers
            r"\bAIza[0-9A-Za-z_\-]{35}\b",  # Google API keys
            r"\bgh[pousr]_[A-Za-z0-9]{36,}\b|\bgithub_pat_[A-Za-z0-9_]{50,}",  # GitHub
            r"\bglpat-[A-Za-z0-9_\-]{20,}",  # GitLab
            r"\bxox[abposr]-[A-Za-z0-9-]{10,}",  # Slack
            r"\b(?:sk|rk)_(?:live|test)_[0-9A-Za-z]{16,}",  # Stripe
            r"\bsk-(?:proj-|ant-|svcacct-)?[A-Za-z0-9_\-]{20,}",  # OpenAI, Anthropic style
            r"\beyJ[A-Za-z0-9_\-]{10,}\.eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}",  # JWT
            # name = value, the value long and mixing letters and digits
            r"\b(?i:password|passwd|pwd|secret|api[_-]?key|access[_-]?key|token)"
            r"\s*[:=]\s*[\"']?(?=[^\s\"']*[A-Za-z])(?=[^\s\"']*\d)[^\s\"']{12,}",
        )
    )
)


def detect_secret(text: str) -> bool:
    """True if ``text`` holds a credential in a known format.

    Example:
        >>> detect_secret("AKIA" + "ABCDEFGHIJKLMNOP"), detect_secret("token expired")
        (True, False)
    """
    return bool(_SECRET.search(text))
