"""Contracts of the routers (decision models) and detectors."""

from __future__ import annotations

import json
import math
from typing import Any, ClassVar

from ..execution.egress import EGRESS_MAX_CHARS
from ..routing.detectors import Detector
from ..routing.labels import LabelSpec, Router, describe_component
from ._base import CANARY, Contract, check, check_equal, run_threads

__all__ = ["DetectorContract", "RouterContract"]


def _check_probabilities(found: Any, labels: tuple[LabelSpec, ...]) -> None:
    names = {label.name for label in labels}
    check(set(found) == names, f"labels {sorted(found)} instead of {sorted(names)}")
    for name, value in found.items():
        check(isinstance(value, int | float) and not isinstance(value, bool), (name, value))
        check(math.isfinite(value) and 0.0 <= value <= 1.0, (name, value))
    check(sum(found.values()) <= 1.0 + 1e-9, sum(found.values()))


class RouterContract(Contract):
    """Contract of a ``Router``: a probability in [0, 1] per label, summing to at most 1.

    Implement :meth:`make_router`; override ``labels``, ``instruction`` and ``texts`` to
    match what your router understands.
    """

    labels: ClassVar[tuple[LabelSpec, ...]] = (
        LabelSpec("simple", "route_simple", "a simple question", ("simple", "rapide")),
        LabelSpec("complexe", "route_llm", "an analysis or a comparison", ("compar", "analys")),
    )
    instruction: ClassVar[str] = "Which handling does this request need?"
    texts: ClassVar[tuple[str, ...]] = (
        "Une question simple et rapide.",
        "Compare les offres A et B et analyse les risques.",
        "",
    )

    def make_router(self) -> Router:
        """The router to check."""
        raise NotImplementedError("make_router() returns the router to check")

    def _inputs(self) -> list[str]:
        return [*self.texts, f"{CANARY} " + "mot " * 5_000]

    def test_the_router_follows_the_protocol(self) -> None:
        check(isinstance(self.make_router(), Router), "isinstance(self.make_router(), Router)")

    def test_probabilities_follow_the_contract(self) -> None:
        router = self.make_router()
        for text in self._inputs():
            _check_probabilities(
                router.probabilities(text, self.labels, self.instruction), self.labels
            )

    def test_answers_are_deterministic(self) -> None:
        router = self.make_router()
        for text in self._inputs():
            first = dict(router.probabilities(text, self.labels, self.instruction))
            check_equal(dict(router.probabilities(text, self.labels, self.instruction)), first)

    def test_concurrent_calls_agree_when_declared_thread_safe(self) -> None:
        router = self.make_router()
        if not getattr(router, "thread_safe", False):
            self.skip("router not declared thread_safe: the gates serialize its calls")
        texts = self._inputs()
        expected = [dict(router.probabilities(t, self.labels, self.instruction)) for t in texts]
        results: dict[int, list[dict[str, float]]] = {}

        def work(index: int) -> None:
            results[index] = [
                dict(router.probabilities(t, self.labels, self.instruction)) for t in texts
            ]

        check_equal(run_threads(8, work), [])
        check(
            all(found == expected for found in results.values()),
            "all(found == expected for found in results.values())",
        )

    def test_the_description_is_json_without_content(self) -> None:
        router = self.make_router()
        for text in self._inputs():
            router.probabilities(text, self.labels, self.instruction)
        described = json.dumps(describe_component(router))
        check(CANARY not in described, "CANARY not in described")


class DetectorContract(Contract):
    """Contract of a detector: ``text -> bool``, deterministic, bounded on long inputs.

    Implement :meth:`make_detector`, and give synthetic ``positives`` (must be detected)
    and ``negatives`` (must not be).
    """

    positives: ClassVar[tuple[str, ...]] = ()
    negatives: ClassVar[tuple[str, ...]] = ()

    def make_detector(self) -> Detector:
        """The detector to check."""
        raise NotImplementedError("make_detector() returns the detector to check")

    def _inputs(self) -> list[str]:
        long = ("synthetic text without personal data " * 6_000)[:EGRESS_MAX_CHARS]
        return [*self.positives, *self.negatives, "", long, "\x00\x1b[2J\u202e"]

    def test_answers_are_booleans(self) -> None:
        detector = self.make_detector()
        for text in self._inputs():
            answer = detector(text)
            check(isinstance(answer, bool), f"answer {answer!r} for {text[:40]!r}: not a bool")

    def test_positives_and_negatives(self) -> None:
        if not self.positives and not self.negatives:
            self.skip("no synthetic positives or negatives given")
        detector = self.make_detector()
        for text in self.positives:
            check(detector(text) is True, text)
        for text in self.negatives:
            check(detector(text) is False, text)

    def test_answers_are_deterministic_and_agree_across_threads(self) -> None:
        detector = self.make_detector()
        texts = self._inputs()
        expected = [detector(text) for text in texts]
        check_equal([detector(text) for text in texts], expected)
        if getattr(detector, "thread_safe", True) is False:
            self.skip("detector declared not thread_safe")
        results: dict[int, list[bool]] = {}

        def work(index: int) -> None:
            results[index] = [detector(text) for text in texts]

        check_equal(run_threads(8, work), [])
        check(
            all(found == expected for found in results.values()),
            "all(found == expected for found in results.values())",
        )

    def test_the_description_is_json_without_content(self) -> None:
        detector = self.make_detector()
        detector(f"{CANARY} synthetic")
        check(
            CANARY not in json.dumps(describe_component(detector)),
            "CANARY not in json.dumps(describe_component(detector))",
        )
