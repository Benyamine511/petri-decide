"""Formal verification: exhaustive exploration and proof report."""

from .explorer import DEFAULT_STATE_LIMIT, verify_net
from .report import (
    BUDGET,
    DEADLOCK,
    MAX_CALLS,
    MAX_FIRES,
    NON_TERMINATION,
    STATE_LIMIT,
    STORE_CONFLICT,
    SUCCESS_UNCONFIRMED,
    SmokeResult,
    VerificationReport,
    Violation,
)

__all__ = [
    "BUDGET",
    "DEADLOCK",
    "DEFAULT_STATE_LIMIT",
    "MAX_CALLS",
    "MAX_FIRES",
    "NON_TERMINATION",
    "STATE_LIMIT",
    "STORE_CONFLICT",
    "SUCCESS_UNCONFIRMED",
    "SmokeResult",
    "VerificationReport",
    "Violation",
    "verify_net",
]
