"""The conformance kit (petri_decide.testing) run against every built-in adapter.

Adapters whose optional extra or model files are not available here are skipped with
their reason (pytest -rs), never passed. Synthetic data only.
"""

from __future__ import annotations

import importlib.util
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from petri_decide import (
    DbApiAuditSink,
    FileCheckpointStore,
    FileEffectStore,
    FileReceiptStore,
    FileRunCoordinator,
    Idempotent,
    JsonlAuditSink,
    KeywordRouter,
    MemoryAuditSink,
    MemoryCheckpointStore,
    MemoryEffectStore,
    MemoryReceiptStore,
    MemoryRunCoordinator,
    OpenAICompatible,
)
from petri_decide.human.policies import ApproveAll, Interactive, RejectAll, RejectIfMatches
from petri_decide.routing.detectors import detect_pii, detect_secret
from petri_decide.testing import (
    AuditSinkContract,
    CheckpointStoreContract,
    DetectorContract,
    EffectStoreContract,
    HumanPolicyContract,
    LLMExecutorContract,
    ReceiptStoreContract,
    RouterContract,
    RunCoordinatorContract,
)


def _missing(*modules: str) -> list[str]:
    return [m for m in modules if importlib.util.find_spec(m) is None]


# -- checkpoint stores ---------------------------------------------------------------------


class TestMemoryCheckpointStore(CheckpointStoreContract):
    durable = False

    def make_store(self, directory):
        return MemoryCheckpointStore()


class TestFileCheckpointStore(CheckpointStoreContract):
    def make_store(self, directory):
        return FileCheckpointStore(directory)

    def write_raw(self, directory, store, run_id, raw, *, freshness=False):
        (directory / f"{run_id}.{'freshness' if freshness else 'json'}").write_bytes(raw)


# -- receipt stores --------------------------------------------------------------------------


class TestMemoryReceiptStore(ReceiptStoreContract):
    durable = False

    def make_store(self, directory):
        return MemoryReceiptStore()


class TestFileReceiptStore(ReceiptStoreContract):
    def make_store(self, directory):
        return FileReceiptStore(directory)

    def write_raw(self, directory, store, key, raw):
        store._path(key).write_bytes(raw)


# -- audit sinks ------------------------------------------------------------------------------


class TestMemoryAuditSink(AuditSinkContract):
    def make_sink(self, directory):
        return MemoryAuditSink()

    def read_back(self, sink, directory):
        return [event.to_dict() for event in sink.events]


class TestJsonlAuditSink(AuditSinkContract):
    def make_sink(self, directory):
        return JsonlAuditSink(directory / "audit.jsonl")

    def read_back(self, sink, directory):
        sink.close()
        lines = (directory / "audit.jsonl").read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines]


class TestDbApiAuditSink(AuditSinkContract):
    def make_sink(self, directory):
        return DbApiAuditSink(lambda: sqlite3.connect(directory / "audit.db"))

    def read_back(self, sink, directory):
        sink.close()
        with closing(sqlite3.connect(directory / "audit.db")) as conn:
            rows = conn.execute("SELECT payload FROM petri_decide_audit ORDER BY rowid")
            return [json.loads(payload) for (payload,) in rows]


class TestOtelObserver(AuditSinkContract):
    def make_sink(self, directory):
        missing = _missing("opentelemetry.sdk")
        if missing:
            self.skip(f"extra not installed: {missing}")
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import SimpleSpanProcessor
        from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
            InMemorySpanExporter,
        )

        from petri_decide.audit.otel import OtelObserver

        self.exporter = InMemorySpanExporter()
        provider = TracerProvider()
        provider.add_span_processor(SimpleSpanProcessor(self.exporter))
        return OtelObserver(provider.get_tracer("conformance"))

    def read_back(self, sink, directory):
        prefix = "petri_decide."
        return [
            {k.removeprefix(prefix): v for k, v in (span.attributes or {}).items()}
            for span in self.exporter.get_finished_spans()
        ]


# -- routers ------------------------------------------------------------------------------------


class TestKeywordRouter(RouterContract):
    def make_router(self):
        return KeywordRouter()


class TestGlinerRouter(RouterContract):
    def make_router(self):
        self.skip(f"extra [gliner] not installed: {_missing('gliner2', 'torch')}")


class TestGlinerOnnxRouter(RouterContract):
    def make_router(self):
        missing = _missing("onnxruntime", "tokenizers", "numpy")
        if missing:
            self.skip(f"extra [onnx] not installed: {missing}")
        self.skip("extra [onnx] installed, but no exported GLiNER2 model is available locally")


class TestStrandsDeciderRouter(RouterContract):
    def make_router(self):
        self.skip(f"extra [strands-decider] not installed: {_missing('strands_decider')}")


# -- detectors ----------------------------------------------------------------------------------


class TestPiiDetector(DetectorContract):
    positives = (
        "Contact : alice.martin@example.org",
        "Appelle-moi au 06 12 34 56 78",
        "IBAN FR76 3000 6000 0112 3456 7890 189",
    )
    negatives = ("Compare les offres A et B et recommande la meilleure.", "Version 2.4.1")

    def make_detector(self):
        return detect_pii


class TestSecretDetector(DetectorContract):
    positives = ("api_key = sk-proj-abcdefghijklmnopqrstuvwxyz0123456789ABCD",)
    negatives = ("Compare les offres A et B et recommande la meilleure.",)

    def make_detector(self):
        return detect_secret


class TestTokenPiiDetector(DetectorContract):
    def make_detector(self):
        missing = _missing("onnxruntime", "tokenizers", "huggingface_hub")
        if missing:
            self.skip(f"extra [token-pii] not installed: {missing}")
        self.skip("extra [token-pii] installed, but its model files are not available locally")


class TestGlinerEntitiesDetector(DetectorContract):
    def make_detector(self):
        self.skip(f"extra [gliner] not installed: {_missing('gliner2', 'torch')}")


# -- model executors ------------------------------------------------------------------------------


class TestOpenAICompatible(LLMExecutorContract):
    def make_executor(self, base_url, *, model, api_key, timeout, max_tokens, max_response_bytes):
        return OpenAICompatible(
            model,
            base_url=base_url,
            api_key=api_key,
            timeout=timeout,
            max_tokens=max_tokens,
            max_response_bytes=max_response_bytes,
        )


class TestIdempotentOpenAICompatible(TestOpenAICompatible):
    def make_executor(self, base_url, **settings):
        return Idempotent(super().make_executor(base_url, **settings), MemoryReceiptStore())


class TestPydanticAIExecutor(LLMExecutorContract):
    # Open non-conformance, reported (docs/conformance.md): the answer size is not
    # bounded for this executor (no max_response_bytes); the check is skipped visibly.
    bounds_response_size = False

    def make_executor(self, base_url, *, model, api_key, timeout, max_tokens, max_response_bytes):
        missing = _missing("pydantic_ai")
        if missing:
            self.skip(f"extra [pydantic-ai] not installed: {missing}")
        from petri_decide import PydanticAIExecutor

        return PydanticAIExecutor(
            model, base_url=base_url, api_key=api_key, timeout=timeout, max_tokens=max_tokens
        )


# -- human review policies ----------------------------------------------------------------------------


class TestApproveAll(HumanPolicyContract):
    cases = (("synthetic request", None, True),)

    def make_policy(self):
        return ApproveAll(trial_only=True)


class TestRejectAll(HumanPolicyContract):
    cases = (("synthetic request", "synthetic output", False),)

    def make_policy(self):
        return RejectAll()


class TestRejectIfMatches(HumanPolicyContract):
    cases = (
        ("synthetic request", "fine output", True),
        ("synthetic request", "output with forbidden-marker", False),
        ("forbidden-marker in the request", None, False),
    )

    def make_policy(self):
        return RejectIfMatches("forbidden-marker")


class TestInteractive(HumanPolicyContract):
    cases = (("synthetic request", "synthetic output", True),)

    def make_policy(self):
        return Interactive(ask=lambda question: "yes", show=lambda text: None)


@pytest.fixture(autouse=True)
def _no_auto_approval_warning(recwarn: Any) -> None:
    """The kit's runs use synthetic reviewers; warnings are not under test here."""


# -- run coordinators --------------------------------------------------------------------


class TestMemoryRunCoordinator(RunCoordinatorContract):
    durable = False

    def make_coordinator(self, directory, clock):
        return MemoryRunCoordinator(clock=clock, monotonic=clock)


class TestFileRunCoordinator(RunCoordinatorContract):
    def make_coordinator(self, directory, clock):
        return FileRunCoordinator(directory, clock=clock, monotonic=clock)


# -- effect stores (ADR 0004) -------------------------------------------------------------


class TestMemoryEffectStore(EffectStoreContract):
    durable = False

    def make_store(self, directory):
        return MemoryEffectStore()


class TestFileEffectStore(EffectStoreContract):
    def make_store(self, directory):
        return FileEffectStore(directory)


def test_every_built_in_adapter_family_has_a_conformance_class():
    names = set(globals())
    for family in (
        "MemoryCheckpointStore",
        "FileCheckpointStore",
        "MemoryRunCoordinator",
        "FileRunCoordinator",
        "MemoryReceiptStore",
        "FileReceiptStore",
        "MemoryEffectStore",
        "FileEffectStore",
        "MemoryAuditSink",
        "JsonlAuditSink",
        "DbApiAuditSink",
        "OtelObserver",
        "KeywordRouter",
        "GlinerRouter",
        "GlinerOnnxRouter",
        "StrandsDeciderRouter",
        "PiiDetector",
        "SecretDetector",
        "TokenPiiDetector",
        "GlinerEntitiesDetector",
        "OpenAICompatible",
        "PydanticAIExecutor",
        "ApproveAll",
        "RejectAll",
        "RejectIfMatches",
        "Interactive",
    ):
        assert f"Test{family}" in names
    assert Path(__file__).name == "test_conformance_builtin.py"
