"""Audit et traçabilité : événements sans données brutes, empreintes, destinations."""

from .chain import (
    DEFAULT_AUDIT_KEY_ENV,
    AuditHasher,
    AuditVerification,
    resolve_audit_key,
    verify_audit,
)
from .events import (
    DECISION,
    EXECUTION_FAILED,
    EXECUTION_STARTED,
    FIRED,
    HOOK_FAILED,
    HUMAN_REVIEW,
    RUN_FINISHED,
    RUN_RESUMED,
    RUN_STARTED,
    AuditEvent,
    AuditSink,
)
from .hashing import sha256_text, stable_hash
from .otel import OtelObserver
from .sinks import DbApiAuditSink, JsonlAuditSink, MemoryAuditSink

__all__ = [
    "DECISION",
    "DEFAULT_AUDIT_KEY_ENV",
    "EXECUTION_FAILED",
    "EXECUTION_STARTED",
    "FIRED",
    "HOOK_FAILED",
    "HUMAN_REVIEW",
    "RUN_FINISHED",
    "RUN_RESUMED",
    "RUN_STARTED",
    "AuditEvent",
    "AuditHasher",
    "AuditSink",
    "AuditVerification",
    "DbApiAuditSink",
    "JsonlAuditSink",
    "MemoryAuditSink",
    "OtelObserver",
    "resolve_audit_key",
    "sha256_text",
    "stable_hash",
    "verify_audit",
]
