"""Cost of the effect lifecycle (ADR 0004) per external effect, measured.

Run:  python benchmarks/effect_costs.py [--effects 300] [--passes 3] [--dir PATH] [--json]

Calls a synthetic executor (no model, no key, no network: it returns a small dict) once
per effect, each with its own idempotency key, under several settings: the executor
alone, ``Idempotent`` with a ``FileReceiptStore`` (0.8.1 behavior), ``Idempotent`` with a
``FileEffectStore`` (journal written before and after the send, fsync each time), and the
same under a ``FileRunCoordinator`` lease (each write fenced by the lease token).
Reports the latency per effect (p50, p95) and the effects per second of each pass. The
numbers measure the file system of the machine that runs the script: run it where you
deploy.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import statistics
import tempfile
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from petri_decide import (
    FileEffectStore,
    FileReceiptStore,
    FileRunCoordinator,
    Idempotent,
    MemoryEffectStore,
)
from petri_decide.execution.task import Task


def _send(task: Any) -> dict[str, Any]:
    return {"ok": True, "transition": task.transition}


def _percentile(values: list[float], q: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(q * (len(ordered) - 1)))]


Build = Callable[[Path], tuple[Callable[[Any], Any], Callable[[int], Any]]]


def _views(
    fence: Callable[[], Any] | None = None, token: int | None = None
) -> Callable[[int], Any]:
    task = Task(run_id="bench-run", text="synthetic request")

    def make(index: int) -> Any:
        view, _ = task.view("pay", 0, index, fence=fence, token=token)
        return view

    return make


def _plain(_directory: Path) -> tuple[Callable[[Any], Any], Callable[[int], Any]]:
    return _send, _views()


def _receipts(directory: Path) -> tuple[Callable[[Any], Any], Callable[[int], Any]]:
    return Idempotent(_send, FileReceiptStore(directory / "receipts")), _views()


def _effects_memory(_directory: Path) -> tuple[Callable[[Any], Any], Callable[[int], Any]]:
    return Idempotent(_send, MemoryEffectStore()), _views()


def _effects(directory: Path) -> tuple[Callable[[Any], Any], Callable[[int], Any]]:
    return Idempotent(_send, FileEffectStore(directory / "effects")), _views()


@contextlib.contextmanager
def _leased(directory: Path) -> Iterator[tuple[Callable[[Any], Any], Callable[[int], Any]]]:
    coordinator = FileRunCoordinator(directory / "leases")
    lease = coordinator.acquire("bench-run", 300.0)
    try:
        yield (
            Idempotent(_send, FileEffectStore(directory / "effects")),
            _views(lambda: coordinator.fenced(lease), lease.token),
        )
    finally:
        coordinator.release(lease)


def _measure(name: str, effects: int, setup: Any, root: Path) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(dir=root) as raw:
        directory = Path(raw)
        manager = setup(directory)
        context = manager if hasattr(manager, "__enter__") else contextlib.nullcontext(manager)
        with context as (executor, views):
            latencies = []
            start = time.perf_counter()
            for index in range(effects):
                view = views(index)
                begin = time.perf_counter()
                executor(view)
                latencies.append(time.perf_counter() - begin)
            elapsed = time.perf_counter() - start
    return {
        "scenario": name,
        "effects": effects,
        "p50_us": round(statistics.median(latencies) * 1e6, 1),
        "p95_us": round(_percentile(latencies, 0.95) * 1e6, 1),
        "effects_per_s": round(effects / elapsed, 1),
    }


SCENARIOS: tuple[tuple[str, Any], ...] = (
    ("executor alone", _plain),
    ("Idempotent + FileReceiptStore (0.8.1)", _receipts),
    ("Idempotent + MemoryEffectStore", _effects_memory),
    ("Idempotent + FileEffectStore", _effects),
    ("Idempotent + FileEffectStore + lease", _leased),
)


def main() -> None:
    """Measure every scenario ``--passes`` times and print the results."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--effects", type=int, default=300)
    parser.add_argument("--passes", type=int, default=3)
    parser.add_argument("--dir", type=Path, default=None)
    parser.add_argument("--json", action="store_true")
    options = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=options.dir) as raw:
        root = Path(raw)
        results = [
            {**_measure(name, options.effects, setup, root), "pass": number}
            for number in range(1, options.passes + 1)
            for name, setup in SCENARIOS
        ]
    if options.json:
        print(json.dumps(results, indent=2))
        return
    for row in results:
        print(
            f"pass {row['pass']}  {row['scenario']:<40} p50 {row['p50_us']:>9.1f} µs"
            f"  p95 {row['p95_us']:>9.1f} µs  {row['effects_per_s']:>9.1f} effects/s"
        )


if __name__ == "__main__":
    main()
