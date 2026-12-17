"""``profile`` and ``strict_exceptions`` root keys: the opt-in production profile (ADR 0006).

``profile: production-strict`` turns the checks of :mod:`petri_decide.profiles` into
startup errors. Each check has a stable name, listed in :data:`STRICT_CHECKS`; the
only way to start despite a failing check is a named exception with its justification::

    profile: production-strict
    strict_exceptions:
      unpinned_model: "internal gateway, model version frozen on the server side"

The default profile (``default``) changes nothing.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Any

from ..errors import ConfigError

__all__ = [
    "DEFAULT_PROFILE",
    "MIN_JUSTIFICATION",
    "PRODUCTION_STRICT",
    "PROFILES",
    "STRICT_CHECKS",
    "parse_profile",
]

DEFAULT_PROFILE = "default"
PRODUCTION_STRICT = "production-strict"
PROFILES = (DEFAULT_PROFILE, PRODUCTION_STRICT)
MIN_JUSTIFICATION = 10
"""Minimal length of the justification of an exception (characters, spaces excluded)."""

STRICT_CHECKS: Mapping[str, str] = MappingProxyType(
    {
        "no_audit": "no audit destination",
        "audit_without_history": "an audit destination cannot read back a run at resumption",
        "unsigned_audit": "no audit key: audit chain and checkpoints not signed (HMAC)",
        "approve_all_reviewer": "a reviewer approves everything automatically",
        "no_output_guard": "executor outputs not inspected (no output_guard, or policy allow)",
        "executor_without_timeout": "an executor sending to a model has no deadline",
        "unbounded_response": "an executor sending to a model has no max_tokens",
        "unpinned_model": "an external model is named without a pinned version",
        "unverified_supply_chain": "a routing or detection model is not pinned or verified",
        "memory_storage": "in-memory audit or checkpoint storage",
        "no_durable_checkpoints": "no durable checkpoint store: no resumption after a crash",
        "checkpoint_store_without_freshness": "checkpoint store without freshness records",
        "checkpoints_without_coordinator": "checkpoints without a run coordinator (leases, "
        "fencing tokens)",
        "effect_without_lifecycle": "an external effect without a durable effect store "
        "(reconciliation, human review), or retried blindly",
        "uncalibrated_routing": "a model-based decision point without conformal calibration",
        "pii_destination_without_policy": "an executor is not covered by the egress guard",
        "unbounded_concurrency": "parallelism above the profile ceiling",
        "no_call_budget": "no net.max_calls budget while executors send to a model",
        "unverified_net": "the formal proof of the net is disabled (require_verified=False)",
    }
)
"""Name and short description of each check of the ``production-strict`` profile."""


def parse_profile(
    profile: Any, exceptions: Any, where: str = "configuration"
) -> tuple[str, Mapping[str, str]]:
    """Validated ``(profile, exceptions)``; ``None`` values mean default and none.

    Raises :class:`ConfigError` for an unknown profile, an unknown check name, a missing
    or too short justification, or exceptions given without the strict profile.
    """
    name = DEFAULT_PROFILE if profile is None else profile
    if name not in PROFILES:
        raise ConfigError(
            f"{where}.profile: unknown profile {name!r} (expected: {', '.join(PROFILES)})"
        )
    if exceptions is None:
        return name, MappingProxyType({})
    if not isinstance(exceptions, Mapping):
        raise ConfigError(f"{where}.strict_exceptions: object {{check: justification}} expected")
    if exceptions and name != PRODUCTION_STRICT:
        raise ConfigError(
            f"{where}.strict_exceptions: only meaningful with profile: {PRODUCTION_STRICT}"
        )
    result: dict[str, str] = {}
    for check, justification in exceptions.items():
        if check not in STRICT_CHECKS:
            raise ConfigError(
                f"{where}.strict_exceptions: unknown check {check!r} "
                f"(expected one of: {', '.join(STRICT_CHECKS)})"
            )
        text = justification.strip() if isinstance(justification, str) else ""
        if len("".join(text.split())) < MIN_JUSTIFICATION:
            raise ConfigError(
                f"{where}.strict_exceptions.{check}: a justification of at least "
                f"{MIN_JUSTIFICATION} characters is required (why this protection can be "
                "relaxed here); it is recorded in the provenance and the audit"
            )
        result[str(check)] = text
    return name, MappingProxyType(result)
