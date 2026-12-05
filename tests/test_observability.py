"""Observability and load (0.7.0): measured on the claims example.

* ``MetricsSink`` aggregates the audit events: latency per transition, failures by
  error type and transition, decisions per point and reason (fallbacks), flags (PII
  blocks), retries, resumes, final states; memory bounded; Prometheus text.
* the shared batch pool reports its saturation in ``Orchestrator.stats``;
* load: slow executors and an unavailable dependency, counts checked;
* the built-in ``pii`` detector caches its result per text fingerprint (measured: 2/3 of
  the CPU of a run), without keeping the text.
"""

from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

import pytest

from helpers import CLAIMS, CLAIMS_DIR, TEMPLATE
from petri_decide import FileCheckpointStore, MetricsSink, Orchestrator
from petri_decide.routing import detectors

sys.path.insert(0, str(CLAIMS_DIR))
import claims_executors as base  # noqa: E402

WATER = ("Dégât des eaux dans la salle de bain.", {"montant": 3_000})  # fan-out
GLASS = ("Bris de glace sur le pare-brise.", {"montant": 400})
VAGUE = ("Il s'est passé quelque chose.", {"montant": 100})  # fallback: expert review


def executors(delay: float = 0.0, *, coverage_down: bool = False):  # type: ignore[no-untyped-def]
    def slow(executor):  # type: ignore[no-untyped-def]
        def run(task):  # type: ignore[no-untyped-def]
            time.sleep(delay)
            return executor(task)

        return run

    def down(task):  # type: ignore[no-untyped-def]
        time.sleep(delay)
        raise ConnectionError("coverage service unavailable")

    chosen = {
        name: slow(getattr(base, name))
        for name in ("fraud_score", "coverage", "synthesis", "payment", "payment_over_limit")
    }
    if coverage_down:
        chosen["coverage"] = down
    return chosen


def test_metrics_per_transition_point_and_run() -> None:
    metrics = MetricsSink()
    orch = Orchestrator(CLAIMS, executors=executors(0.01), audit=metrics)
    for text, data in (WATER, GLASS, VAGUE):
        orch.run(text, data=data)
    snap = metrics.snapshot()
    pay = snap["transitions"]["pay_claim"]
    assert pay["executions"] == 3 and pay["failures"] == 0
    assert pay["latency_ms"]["count"] == 3 and pay["latency_ms"]["sum"] >= 30
    assert snap["transitions"]["analyze_fraud"]["executions"] == 1
    tri = snap["points"]["tri"]
    assert tri["decisions"] == 3
    assert tri["routed"] == 2 and tri["fallback"] == 1
    assert tri["reasons"]["below_tau"] == 1
    assert snap["runs"]["started"] == 3 and snap["runs"]["finished"] == 3
    assert snap["runs"]["final_states"] == {"paid": 3}
    assert snap["runs"]["latency_ms"]["count"] == 3
    assert metrics.quantile("pay_claim", 0.5) >= 10


def test_unavailable_dependency_is_counted_by_type_and_transition() -> None:
    metrics = MetricsSink()
    orch = Orchestrator(CLAIMS, executors=executors(coverage_down=True), audit=metrics)
    results = [orch.run(*WATER[:1], data=WATER[1]) for _ in range(4)]
    assert {r.final_state for r in results} == {"paid"}  # degraded branch, expert approves
    coverage = metrics.snapshot()["transitions"]["check_coverage"]
    assert coverage["failures"] == 4
    assert coverage["errors"] == {"ConnectionError": 4}
    assert metrics.snapshot()["transitions"]["degraded_coverage"]["fires"] == 4


def test_pii_flags_are_counted() -> None:
    metrics = MetricsSink()

    def llm(task):  # type: ignore[no-untyped-def]
        task.charge(1)
        return "ok"

    orch = Orchestrator(TEMPLATE, executors={"llm": llm}, audit=metrics)
    orch.run("Compare les offres et écris à jean.dupont@example.org le résultat.")
    snap = metrics.snapshot()
    assert snap["flags"]["pii"] >= 1


def test_retries_and_resumes_are_counted(tmp_path: Path) -> None:
    metrics = MetricsSink()
    attempts = {"n": 0}

    def flaky(task):  # type: ignore[no-untyped-def]
        attempts["n"] += 1
        task.charge(1)
        if attempts["n"] == 1:
            raise TimeoutError("model timeout")
        return "ok"

    store = FileCheckpointStore(tmp_path / "cp")
    orch = Orchestrator(TEMPLATE, executors={"llm": flaky}, audit=metrics, checkpoints=store)
    orch.run("Compare les offres A et B et recommande la meilleure.", run_id="r1")
    snap = metrics.snapshot()
    assert snap["retries"] == 1
    assert snap["transitions"]["run_llm"]["errors"] == {"TimeoutError": 1}
    orch.resume("r1")  # finished: returns its result, nothing replayed
    assert metrics.snapshot()["runs"]["resumed"] == 0


def test_in_flight_runs_are_bounded() -> None:
    metrics = MetricsSink(max_in_flight=5)
    orch = Orchestrator(CLAIMS, executors=executors(), audit=metrics)
    for _ in range(20):
        orch.run(*GLASS[:1], data=GLASS[1])
    assert len(metrics._in_flight) <= 5  # noqa: SLF001 (bounded memory)


def test_prometheus_text() -> None:
    metrics = MetricsSink()
    Orchestrator(CLAIMS, executors=executors(), audit=metrics).run(*GLASS[:1], data=GLASS[1])
    text = metrics.prometheus()
    assert 'petri_decide_executions_total{transition="pay_claim"} 1' in text
    assert 'petri_decide_execution_latency_ms_bucket{transition="pay_claim",le="+Inf"} 1' in text
    assert 'petri_decide_runs_finished_total{final_state="paid"} 1' in text
    assert "Bris" not in text  # labels are names, never request text


def test_batch_pool_saturation_is_visible_in_stats() -> None:
    orch = Orchestrator(CLAIMS, executors=executors(0.05), max_workers=1)
    threads = [
        threading.Thread(target=orch.run, args=(WATER[0],), kwargs={"data": WATER[1]})
        for _ in range(3)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    stats = orch.stats
    assert stats["batch_pool_workers"] == 1
    assert stats["batch_pool_tasks"] == 6  # 3 fan-outs of 2 parallel executors
    assert stats["batch_pool_peak"] == 1
    assert stats["batch_pool_waits"] >= 3 and stats["batch_pool_wait_ms"] >= 50


def test_load_with_slow_executors_and_a_dependency_down() -> None:
    metrics = MetricsSink()
    orch = Orchestrator(CLAIMS, executors=executors(0.005, coverage_down=True), audit=metrics)
    items = [{"text": WATER[0], "data": WATER[1]}, {"text": GLASS[0], "data": GLASS[1]}] * 20
    results = list(orch.run_many(items, concurrency=8))
    orch.close()
    assert len(results) == 40 and {r.final_state for r in results} == {"paid"}
    snap = metrics.snapshot()
    assert snap["transitions"]["check_coverage"]["errors"] == {"ConnectionError": 20}
    assert snap["runs"]["finished"] == 40


def test_pii_detection_is_cached_by_fingerprint_without_the_text() -> None:
    detectors.clear_detection_cache()
    calls = {"n": 0}
    real = detectors._detect_pii_uncached  # noqa: SLF001

    def counting(text: str) -> bool:
        calls["n"] += 1
        return real(text)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(detectors, "_detect_pii_uncached", counting)
        text = "Écrivez à jean.dupont@example.org"
        assert detectors.detect_pii(text) is True
        assert detectors.detect_pii(text) is True
        assert detectors.detect_pii("Rien de personnel ici.") is False
    assert calls["n"] == 2
    cached = detectors._PII_CACHE  # noqa: SLF001
    assert all(isinstance(key, bytes) and len(key) == 16 for key in cached)
    assert not any(isinstance(key, str) for key in cached)
    for i in range(detectors.PII_CACHE_SIZE + 10):
        detectors.detect_pii(f"texte {i}")
    assert len(detectors._PII_CACHE) <= detectors.PII_CACHE_SIZE  # noqa: SLF001
