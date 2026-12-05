"""Exception aliases with the ``Error`` suffix are the very same classes."""

from __future__ import annotations

import pytest

import petri_decide
from petri_decide import errors


@pytest.mark.parametrize(
    ("alias", "name"),
    [
        ("ContractViolationError", "ContractViolation"),
        ("MalformedInputError", "MalformedInput"),
        ("BudgetExceededError", "BudgetExceeded"),
        ("NotExecutedError", "NotExecuted"),
        ("OutcomeUnknownError", "OutcomeUnknown"),
    ],
)
def test_alias_is_the_same_class(alias, name):
    assert getattr(errors, alias) is getattr(errors, name)
    assert getattr(petri_decide, alias) is getattr(petri_decide, name)
    assert alias in petri_decide.__all__ and name in petri_decide.__all__
    with pytest.raises(getattr(petri_decide, alias), match="^x$"):
        raise getattr(petri_decide, name)("x")


def test_every_public_exception_name_ends_with_error_or_has_an_alias():
    for name in petri_decide.__all__:
        obj = getattr(petri_decide, name)
        if (
            isinstance(obj, type)
            and issubclass(obj, Exception)
            and not issubclass(obj, Warning)  # warnings end with "Warning"
            and not name.endswith("Error")
        ):
            assert hasattr(petri_decide, f"{name}Error"), name
