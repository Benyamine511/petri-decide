"""External effects: durable records, reconciliation and human review (ADR 0004).

Wrap an executor with an external effect in
:class:`~petri_decide.execution.idempotency.Idempotent` and give it an effect store
(:class:`FileEffectStore` in production) and, when the remote side can be asked about a
key, a :class:`Reconciler`. See :mod:`petri_decide.effects.lifecycle` for what is
guaranteed and what is not, and ``docs/effects.md``.
"""

from __future__ import annotations

from .lifecycle import Reconciler, Reconciliation
from .records import EFFECT_FORMAT, TRANSITIONS, EffectRecord, EffectState, advance
from .review import DECISIONS, EffectSummary, ReviewQueue
from .stores import EffectStore, FileEffectStore, MemoryEffectStore

__all__ = [
    "DECISIONS",
    "EFFECT_FORMAT",
    "TRANSITIONS",
    "EffectRecord",
    "EffectState",
    "EffectStore",
    "EffectSummary",
    "FileEffectStore",
    "MemoryEffectStore",
    "Reconciler",
    "Reconciliation",
    "ReviewQueue",
    "advance",
]
