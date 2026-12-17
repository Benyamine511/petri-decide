"""Shared helpers of the contracts (internal)."""

from __future__ import annotations

import tempfile
import threading
import unittest
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, NoReturn, TypeVar

__all__ = [
    "CANARY",
    "SYNTHETIC_REQUEST",
    "Contract",
    "ManualClock",
    "check",
    "check_equal",
    "example_orchestrator",
    "present",
    "run_threads",
]

CANARY = "CANARY-conformance-7f3a9c"
"""Synthetic marker that must never appear where content is forbidden."""


def check(condition: object, message: object) -> None:
    """Fail the current check (AssertionError) unless ``condition`` holds.

    Not an ``assert`` statement: the checks must also fail under ``python -O``.
    """
    if not condition:
        raise AssertionError(message)


def check_equal(found: object, expected: object) -> None:
    """Fail the current check unless ``found == expected``, showing both."""
    if found != expected:
        raise AssertionError(f"{found!r} != {expected!r}")


_T = TypeVar("_T")


def present(value: _T | None, what: str) -> _T:
    """``value``, or fail the current check if it is ``None``."""
    if value is None:
        raise AssertionError(f"{what} is None")
    return value


class ManualClock:
    """Clock moved by hand (seconds): deterministic leases and deadlines in tests.

    Call it to read the time; :meth:`advance` moves it forward. Pass the same clock as
    a coordinator's ``clock`` and ``monotonic`` to simulate a paused worker.
    """

    def __init__(self, now: float = 0.0) -> None:
        self._now = float(now)
        self._lock = threading.Lock()

    def __call__(self) -> float:
        with self._lock:
            return self._now

    def advance(self, seconds: float) -> None:
        """Move the clock forward by ``seconds`` (never backward)."""
        if seconds < 0:
            raise ValueError("a manual clock only moves forward")
        with self._lock:
            self._now += seconds


class Contract:
    """Base of the contracts: plain class, collected by pytest through a ``Test*`` subclass."""

    @contextmanager
    def workspace(self) -> Iterator[Path]:
        """A fresh temporary folder, deleted afterwards."""
        with tempfile.TemporaryDirectory(prefix="petri-conformance-") as directory:
            yield Path(directory)

    @staticmethod
    def skip(reason: str) -> NoReturn:
        """Skip the current check, visibly (pytest and unittest show the reason)."""
        raise unittest.SkipTest(reason)


def run_threads(count: int, work: Callable[[int], Any]) -> list[BaseException]:
    """Run ``work(i)`` in ``count`` threads started together; the exceptions raised."""
    errors: list[BaseException] = []
    lock = threading.Lock()
    barrier = threading.Barrier(count)

    def target(index: int) -> None:
        try:
            barrier.wait()
            work(index)
        except BaseException as exc:  # noqa: BLE001 (reported to the check)
            with lock:
                errors.append(exc)

    threads = [threading.Thread(target=target, args=(i,)) for i in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return errors


def example_orchestrator(**options: Any) -> Any:
    """Orchestrator on the reference workflow with a local synthetic executor."""
    from .. import Orchestrator, example_config

    options.setdefault("human", lambda task: True)
    return Orchestrator(
        example_config(),
        executors={"llm": lambda task: f"synthetic answer {CANARY}-output"},
        **options,
    )


SYNTHETIC_REQUEST = f"Compare les offres A et B et recommande la meilleure. {CANARY}-text"
"""Request of the reference workflow (routed to the model executor), with a canary."""
