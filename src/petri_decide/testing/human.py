"""Contract of the human review policies."""

from __future__ import annotations

from typing import Any, ClassVar

from ..execution.task import Task
from ..human.policies import HumanPolicy
from ._base import SYNTHETIC_REQUEST, Contract, check, check_equal, example_orchestrator

__all__ = ["HumanPolicyContract"]


class HumanPolicyContract(Contract):
    """Contract of a human review policy: ``TaskView -> bool``, never anything else.

    Implement :meth:`make_policy`; give ``cases``, synthetic ``(text, output, approved)``
    triples the policy must decide as stated.
    """

    cases: ClassVar[tuple[tuple[str, Any, bool], ...]] = ()

    def make_policy(self) -> HumanPolicy:
        """The policy to check."""
        raise NotImplementedError("make_policy() returns the policy to check")

    def _view(self, text: str, output: Any) -> Any:
        return Task("conformance-run", text, output=output).view("approve", 0)[0]

    def test_answers_are_booleans_even_on_hostile_text(self) -> None:
        policy = self.make_policy()
        for text, output in (
            ("synthetic request", None),
            ("\x1b[2J\u202e synthetic", "output \x1b]0;title\x07"),
            ("", {"nested": ["value"]}),
        ):
            view = self._view(text, output)
            check(isinstance(policy(view), bool), "isinstance(policy(view), bool)")
            check_equal(view.text, text)  # the view is not modified

    def test_the_stated_cases_are_decided_as_stated(self) -> None:
        if not self.cases:
            self.skip("no synthetic cases given")
        policy = self.make_policy()
        for text, output, approved in self.cases:
            check(policy(self._view(text, output)) is approved, text)

    def test_works_as_the_reviewer_of_a_run(self) -> None:
        orch = example_orchestrator(human=self.make_policy())
        result = orch.run(SYNTHETIC_REQUEST, run_id="conformance-run")
        check(
            result.final_state in ("deployed", "rejected"),
            'result.final_state in ("deployed", "rejected")',
        )
