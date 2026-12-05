"""Load test of the claims example: slow executors, an unavailable dependency, concurrency.

Run:  python benchmarks/load.py [--runs 200] [--json]

Each scenario runs the same requests with ``run_many`` and reports the throughput, the
run latency (p50, p95, max), the saturation of the shared batch pool
(``Orchestrator.stats``) and the failures seen by :class:`~petri_decide.MetricsSink`.
The executors simulate a remote service with ``time.sleep``: the numbers measure the
orchestration, not a model.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from petri_decide import MemoryAuditSink, MetricsSink, Orchestrator, TaskView

CLAIMS = Path(__file__).resolve().parent.parent / "examples" / "claims" / "claims.yaml"
sys.path.insert(0, str(CLAIMS.parent))

import claims_executors as base  # noqa: E402  (example executors, next to claims.yaml)

REQUESTS = [
    ("Dégât des eaux dans la salle de bain.", {"montant": 3_000}),  # fan-out, fan-in, pay
    ("Incendie dans la cuisine.", {"montant": 2_000}),
    ("Bris de glace sur le pare-brise.", {"montant": 400}),  # express
    ("Vol de nuit, aucun témoin.", {"montant": 15_000}),  # over the limit: manager
]
NAMES = ("fraud_score", "coverage", "synthesis", "payment", "payment_over_limit")


def slow(executor: Callable[[TaskView], Any], seconds: float) -> Callable[[TaskView], Any]:
    """The executor, after waiting ``seconds`` (a remote service)."""

    def run(task: TaskView) -> Any:
        time.sleep(seconds)
        return executor(task)

    return run


def unavailable(seconds: float) -> Callable[[TaskView], Any]:
    """A service that fails after its timeout."""

    def run(_task: TaskView) -> Any:
        time.sleep(seconds)
        raise ConnectionError("coverage service unavailable")

    return run


def scenario(name: str, delay: float, *, down: bool, concurrency: int, runs: int) -> dict[str, Any]:
    """Run one scenario and return its measures."""
    executors = {n: slow(getattr(base, n), delay) for n in NAMES}
    if down:
        executors["coverage"] = unavailable(delay)
    events, metrics = MemoryAuditSink(), MetricsSink()
    orch = Orchestrator(CLAIMS, executors=executors, audit=[events, metrics], max_workers=8)
    items = [
        {"text": REQUESTS[i % len(REQUESTS)][0], "data": REQUESTS[i % len(REQUESTS)][1]}
        for i in range(runs)
    ]
    started = time.perf_counter()
    results = list(orch.run_many(items, concurrency=concurrency))
    wall = time.perf_counter() - started
    orch.close()
    begun = {e.run_id: e.ts for e in events.events if e.kind == "run_started"}
    latencies = sorted(
        (e.ts - begun[e.run_id]) * 1000 for e in events.events if e.kind == "run_finished"
    )
    snap, stats = metrics.snapshot(), orch.stats
    return {
        "scenario": name,
        "executor_delay_ms": delay * 1000,
        "concurrency": concurrency,
        "runs": len(results),
        "throughput_runs_per_s": round(len(results) / wall, 1),
        "run_p50_ms": round(statistics.median(latencies), 1),
        "run_p95_ms": round(latencies[int(0.95 * (len(latencies) - 1))], 1),
        "run_max_ms": round(latencies[-1], 1),
        "final_states": snap["runs"]["final_states"],
        "errors": {n: t["errors"] for n, t in snap["transitions"].items() if t["errors"]},
        "pool": {
            k[len("batch_pool_") :]: v for k, v in stats.items() if k.startswith("batch_pool_")
        },
    }


def main() -> None:
    """Run the scenarios and print the table (or JSON)."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=200)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    n = args.runs
    rows = [
        scenario("no delay", 0.0, down=False, concurrency=1, runs=n),
        scenario("no delay", 0.0, down=False, concurrency=8, runs=n),
        scenario("executors 20 ms", 0.02, down=False, concurrency=1, runs=n // 4),
        scenario("executors 20 ms", 0.02, down=False, concurrency=8, runs=n),
        scenario("executors 20 ms", 0.02, down=False, concurrency=32, runs=n),
        scenario("coverage down (20 ms timeout)", 0.02, down=True, concurrency=8, runs=n),
    ]
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return
    for row in rows:
        pool = row["pool"]
        print(
            f"{row['scenario']:30s} c={row['concurrency']:<3d}"
            f" {row['throughput_runs_per_s']:7.1f} run/s"
            f"  p50 {row['run_p50_ms']:6.1f}  p95 {row['run_p95_ms']:6.1f} ms"
            f"  pool peak {pool['peak']}/{pool['workers']}"
            f" waits {pool['waits']}/{pool['tasks']} ({pool['wait_ms']} ms)"
        )
        print(f"    final states {row['final_states']}  errors {row['errors']}")


if __name__ == "__main__":
    main()
