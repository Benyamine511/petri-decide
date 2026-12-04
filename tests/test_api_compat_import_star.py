"""Round 3b (RevueCode R3-N5): ``import *`` and the 11 constants restored in 0.6.0.

The constants that 0.5.0 re-exported from ``petri_decide.orchestrator`` and
``petri_decide.config.loader`` are importable by name again, with a
``DeprecationWarning``. They are deliberately left out of ``__all__``: listing them would
emit the deprecation warnings on every ``import *`` (also for code that does not use
them) and make them public names of 0.6.0 again. The migration guide says so.
"""

import importlib
import warnings
from pathlib import Path

import pytest

from petri_decide._deprecated import LOADER_MOVED, ORCHESTRATOR_MOVED

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    ("module", "names"),
    [
        ("petri_decide.orchestrator", ORCHESTRATOR_MOVED),
        ("petri_decide.config.loader", LOADER_MOVED),
    ],
)
def test_import_star_is_silent_and_named_imports_still_work(module, names):
    namespace: dict = {}
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        exec(f"from {module} import *", namespace)
    assert not set(names) & set(namespace)
    imported = importlib.import_module(module)
    for name in names:
        with pytest.warns(DeprecationWarning, match=name):
            getattr(imported, name)


def test_the_migration_guide_explains_import_star():
    text = (ROOT / "docs" / "migration-0.6.0.md").read_text(encoding="utf-8")
    assert "`from petri_decide.orchestrator import *`" in text
    assert "not in `__all__`" in text
