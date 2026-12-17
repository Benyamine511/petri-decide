"""Cost of the durability layer: checkpoints (fsync) and audit (fsync policy), measured.

Run:  python benchmarks/persistence_costs.py [--runs 200] [--dir PATH] [--json]

Runs the bundled reference workflow (``example_config()``: no model, no key, no network)
with the same synthetic requests under several persistence settings and reports the
throughput, the run latency (p50, p95, p99) and the number of checkpoint writes per run,
with and without the run coordinator (leases and fencing, ADR 0003; per-operation costs
of the coordinator itself: benchmarks/coordinator_backends.py).
A random audit key is generated in memory for the run and never printed. The numbers
measure the file system of the machine that runs the script: run it where you deploy.
"""

from __future__ import annotations

import argparse
import json
import secrets
import statistics
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from petri_decide import (
    FileCheckpointStore,
    FileRunCoordinator,
    JsonlAuditSink,
    MemoryAuditSink,
    Orchestrator,
    example_config,
)

TEXTS = (
    "Résume ce paragraphe.",
    "Compare les offres A et B et recommande la meilleure.",
)


class CountingStore(FileCheckpointStore):
    """FileCheckpointStore that counts its writes."""

    saves = 0

    def save(self, run_id: str, state: dict[str, Any]) -> None:
        """Count, then save."""
        CountingStore.saves += 1
        super().save(run_id, state)


def _percentile(values: list[float], q: float) -> float:
    ordered = sorted(values)
    index = min(len(ordered) - 1, round(q * (len(ordered) - 1)))
    return ordered[index]


def _scenario(
    name: str, runs: int, build: Callable[[], Orchestrator], concurrency: int
) -> dict[str, Any]:
    CountingStore.saves = 0
    with build() as orch:
        items = [TEXTS[i % len(TEXTS)] for i in range(runs)]
        latencies: list[float] = []
        started = time.perf_counter()
        if concurrency == 1:
            for text in items:
                t0 = time.perf_counter()
                orch.run(text)
                latencies.append((time.perf_counter() - t0) * 1000)
        else:
            orch.run_many(items, concurrency=concurrency)
        elapsed = time.perf_counter() - started
    row: dict[str, Any] = {
        "scenario": name,
        "concurrency": concurrency,
        "runs": runs,
        "throughput_run_s": round(runs / elapsed, 1),
        "checkpoint_writes_per_run": round(CountingStore.saves / runs, 2),
    }
    if latencies:
        row.update(
            p50_ms=round(statistics.median(latencies), 2),
            p95_ms=round(_percentile(latencies, 0.95), 2),
            p99_ms=round(_percentile(latencies, 0.99), 2),
        )
    return row


def main() -> None:
    """Run every scenario and print one line (or JSON) per scenario."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=200)
    parser.add_argument("--dir", default=None, help="directory on the disk to measure")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    key = secrets.token_urlsafe(32)  # synthetic, in memory only
    base = Path(tempfile.mkdtemp(prefix="petri-bench-", dir=args.dir))
    counter = iter(range(1_000_000))

    def fresh(name: str) -> Path:
        path = base / f"{name}-{next(counter)}"
        path.mkdir()
        return path

    def memory() -> Orchestrator:
        return Orchestrator(example_config(), audit=MemoryAuditSink(), audit_key=key)

    def files(fsync: str) -> Callable[[], Orchestrator]:
        def build() -> Orchestrator:
            folder = fresh(fsync)
            return Orchestrator(
                example_config(),
                checkpoints=CountingStore(folder / "checkpoints"),
                audit=JsonlAuditSink(folder / "audit.jsonl", fsync=fsync),
                audit_key=key,
            )

        return build

    def checkpoints_only() -> Orchestrator:
        folder = fresh("ckpt")
        return Orchestrator(
            example_config(),
            checkpoints=CountingStore(folder / "checkpoints"),
            audit=MemoryAuditSink(),
            audit_key=key,
        )

    def coordinated() -> Orchestrator:
        folder = fresh("coord")
        return Orchestrator(
            example_config(),
            checkpoints=CountingStore(folder / "checkpoints"),
            coordinator=FileRunCoordinator(folder / "leases"),
            audit=MemoryAuditSink(),
            audit_key=key,
        )

    per_event, per_run = files("per_event"), files("per_run")
    rows = [
        _scenario("memory audit, no checkpoints", args.runs, memory, 1),
        _scenario("file checkpoints, memory audit", args.runs, checkpoints_only, 1),
        _scenario("file checkpoints + FileRunCoordinator, memory audit", args.runs, coordinated, 1),
        _scenario("file checkpoints, memory audit", args.runs, checkpoints_only, 8),
        _scenario("file checkpoints + FileRunCoordinator, memory audit", args.runs, coordinated, 8),
        _scenario("file checkpoints + jsonl audit fsync=per_event", args.runs, per_event, 1),
        _scenario("file checkpoints + jsonl audit fsync=per_run", args.runs, per_run, 1),
        _scenario("file checkpoints + jsonl audit fsync=per_event", args.runs, per_event, 8),
    ]
    if args.json:
        print(json.dumps(rows, indent=2))
    else:
        for row in rows:
            print(row)


if __name__ == "__main__":
    main()
