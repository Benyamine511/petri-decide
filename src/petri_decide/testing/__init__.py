"""Conformance kit for adapters: run the contract of a protocol against your own adapter.

petri-decide accepts your own checkpoint store, run coordinator, receipt store, effect
store, reconciler, audit sink, router, detector, model executor or human review policy.
Each protocol has a **contract** here: a plain class whose ``test_*`` methods check what
the orchestrator relies on, beyond the Python signature (atomicity, durability,
concurrency, behavior after a failed write, expected errors, formats, bounded reads, no
content in error messages). Subclass
it in your test suite and say how to build your adapter::

    # tests/test_my_store.py (collected by pytest because the class name starts with Test)
    from petri_decide.testing import CheckpointStoreContract

    class TestMyStore(CheckpointStoreContract):
        def make_store(self, directory):
            return MyStore(directory)

The contracts import nothing beyond petri-decide and the standard library (no pytest
dependency at run time): they work with pytest (collected through your ``Test*``
subclass) and with ``unittest`` (mix them with ``unittest.TestCase``). A check that does not
apply to an adapter (optional capability not implemented, adapter declared not
durable...) is **skipped** with its reason (``unittest.SkipTest``, shown by
``pytest -rs``), never passed silently. See docs/conformance.md.

The built-in adapters run these contracts in petri-decide's own suite
(tests/test_conformance_builtin.py).
"""

from __future__ import annotations

from ._base import ManualClock
from .audit import AuditSinkContract
from .coordination import RunCoordinatorContract
from .effects import EffectStoreContract, ReconcilerContract
from .executors import LLMExecutorContract, LocalModelServer
from .human import HumanPolicyContract
from .routing import DetectorContract, RouterContract
from .stores import CheckpointStoreContract, ReceiptStoreContract

__all__ = [
    "AuditSinkContract",
    "CheckpointStoreContract",
    "DetectorContract",
    "EffectStoreContract",
    "HumanPolicyContract",
    "LLMExecutorContract",
    "LocalModelServer",
    "ManualClock",
    "ReceiptStoreContract",
    "ReconcilerContract",
    "RouterContract",
    "RunCoordinatorContract",
]
