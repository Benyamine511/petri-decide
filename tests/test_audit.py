"""Audit: sequence of events, no raw data, bundled destinations."""

import json
import sqlite3
from contextlib import closing

import pytest

from helpers import CLAIMS, TEMPLATE
from petri_decide import (
    DbApiAuditSink,
    ExecutionError,
    JsonlAuditSink,
    MemoryAuditSink,
    Orchestrator,
    OtelObserver,
)
from petri_decide.audit import sha256_text

SECRET = "Compare les offres CONFIDENTIEL-XYZ et recommande la meilleure."


def test_event_sequence_without_raw_data():
    sink = MemoryAuditSink()
    Orchestrator(TEMPLATE, audit=sink).run(SECRET)
    kinds = [e.kind for e in sink.events]
    assert kinds[0] == "run_started" and kinds[-1] == "run_finished"
    assert kinds.count("decision") == 1 and "human_review" in kinds
    assert [e.seq for e in sink.events] == list(range(1, len(kinds) + 1))
    # 0.6.0 (SecOps M5): no reversible fingerprint without audit key.
    assert {e.input_hash for e in sink.events} == {"unkeyed"}
    assert sha256_text(SECRET) not in json.dumps([e.to_dict() for e in sink.events])
    assert "CONFIDENTIEL" not in json.dumps([e.to_dict() for e in sink.events])
    decision = next(e for e in sink.events if e.kind == "decision")
    assert (decision.label, decision.reason, decision.point) == ("complexe", "confident", "tri")
    fired = [e for e in sink.events if e.kind == "fired" and e.transition == "run_llm"]
    assert fired and fired[0].output_hash is None  # no fingerprint without key (0.6.0)
    review = next(e for e in sink.events if e.kind == "human_review")
    assert review.reason == "approved" and review.extra == {"reviewer": "default"}


def test_failures_are_traced_without_their_message():
    def failing(task):
        raise ExecutionError("détail SENSIBLE")

    sink = MemoryAuditSink()
    Orchestrator(TEMPLATE, executors={"llm": failing}, audit=sink).run(SECRET)
    failures = [e for e in sink.events if e.kind == "execution_failed"]
    assert len(failures) == 2
    assert failures[0].error_type == "ExecutionError" and failures[0].error_hash is None
    assert "SENSIBLE" not in json.dumps([e.to_dict() for e in sink.events])


def test_second_point_hashes_what_it_routed():
    sink = MemoryAuditSink()
    key = "test-audit-key-0123456789abcdef"  # content fingerprints need a key (0.6.0)
    Orchestrator(CLAIMS, audit=sink, audit_key=key).run("Dégât des eaux.", data={"montant": 100})
    decisions = {e.point: e for e in sink.events if e.kind == "decision"}
    assert decisions["tri"].content_hash == decisions["tri"].input_hash
    assert decisions["decision"].content_hash != decisions["decision"].input_hash


def test_jsonl_sink(tmp_path):
    path = tmp_path / "logs" / "audit.jsonl"
    with Orchestrator(TEMPLATE, audit=JsonlAuditSink(path)) as orch:
        orch.run("Résume ce texte.")
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    assert rows[0]["kind"] == "run_started" and all("run_id" in r for r in rows)


def test_dbapi_sink_with_sqlite(tmp_path):
    database = tmp_path / "audit.db"
    sink = DbApiAuditSink(lambda: sqlite3.connect(database, check_same_thread=False))
    memory = MemoryAuditSink()
    Orchestrator(TEMPLATE, audit=[sink, memory]).run("Résume ce texte.")
    sink.close()
    sink.close()
    with closing(sqlite3.connect(database)) as conn:
        rows = conn.execute("SELECT kind, payload FROM petri_decide_audit ORDER BY seq").fetchall()
    assert [r[0] for r in rows] == [e.kind for e in memory.events]
    assert json.loads(rows[0][1])["kind"] == "run_started"


def test_dbapi_format_paramstyle_and_validation():
    statements = []

    class Cursor:
        def execute(self, sql, params=None):
            statements.append(sql)

    class Conn:
        def cursor(self):
            return Cursor()

        def commit(self):
            pass

        def close(self):
            pass

    Orchestrator(TEMPLATE, audit=DbApiAuditSink(Conn, paramstyle="format")).run("Résume.")
    assert "CREATE TABLE IF NOT EXISTS" in statements[0]
    assert "%s" in statements[1]
    with pytest.raises(ValueError, match="invalid table name"):
        DbApiAuditSink(Conn, table="x; DROP")
    with pytest.raises(ValueError, match="paramstyle must be"):
        DbApiAuditSink(Conn, paramstyle="named")


def test_audit_is_fail_closed():
    class Broken:
        def emit(self, event):
            raise OSError("disque plein")

    with pytest.raises(OSError, match="disque plein"):
        Orchestrator(TEMPLATE, audit=[Broken()]).run("Résume.")


def test_opentelemetry_spans():
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    Orchestrator(TEMPLATE, audit=OtelObserver(provider.get_tracer("test"))).run(SECRET)
    spans = exporter.get_finished_spans()
    assert "petri_decide.decision" in [s.name for s in spans]
    assert all("petri_decide.run_id" in s.attributes for s in spans)
    assert "CONFIDENTIEL" not in str([dict(s.attributes) for s in spans])
    OtelObserver().emit(_event())  # default global tracer (no-op without a configured SDK)


def _event():
    from petri_decide import AuditEvent

    return AuditEvent(
        run_id="r", seq=1, ts=0.0, kind="run_started", input_hash="h", config_hash="c"
    )
