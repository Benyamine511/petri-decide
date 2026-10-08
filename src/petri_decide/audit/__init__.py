"""Audit et traçabilité : événements sans données brutes, empreintes, destinations."""

from .events import (
    DECISION,
    EXECUTION_FAILED,
    FIRED,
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
    "EXECUTION_FAILED",
    "FIRED",
    "HUMAN_REVIEW",
    "RUN_FINISHED",
    "RUN_RESUMED",
    "RUN_STARTED",
    "AuditEvent",
    "AuditSink",
    "DbApiAuditSink",
    "JsonlAuditSink",
    "MemoryAuditSink",
    "OtelObserver",
    "sha256_text",
    "stable_hash",
]
