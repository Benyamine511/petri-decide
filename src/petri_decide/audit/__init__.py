"""Audit and traceability: events without raw data, fingerprints, sinks."""

from .chain import (
    DEFAULT_AUDIT_KEY_ENV,
    AuditHasher,
    AuditVerification,
    FileMode,
    RunStatus,
    resolve_audit_key,
    verify_audit,
)
from .events import (
    DECISION,
    EFFECT,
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
from .metrics import MetricsSink
from .otel import OtelObserver
from .sinks import DbApiAuditSink, JsonlAuditSink, MemoryAuditSink

__all__ = [
    "DECISION",
    "DEFAULT_AUDIT_KEY_ENV",
    "EFFECT",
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
    "FileMode",
    "JsonlAuditSink",
    "MemoryAuditSink",
    "MetricsSink",
    "OtelObserver",
    "RunStatus",
    "resolve_audit_key",
    "sha256_text",
    "stable_hash",
    "verify_audit",
]
