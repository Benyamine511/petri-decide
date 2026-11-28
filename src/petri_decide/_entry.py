"""Shortest entry points: ``load`` and ``example_config``."""

from __future__ import annotations

from importlib import resources
from pathlib import Path
from typing import Any

from .config import WorkflowConfig
from .orchestrator import Orchestrator

__all__ = [
    "example_config",
    "load",
]


def load(config: str | Path | dict[str, Any] | WorkflowConfig, **options: Any) -> Orchestrator:
    """Load a workflow, **prove** it, and return the orchestrator ready to ``run``.

    Same as ``Orchestrator(config, **options)``; ``options`` takes the same parameters
    (``executors``, ``checkpoints``, ``audit``, ``retention``...).

    >>> import petri_decide
    >>> workflow = petri_decide.load(petri_decide.example_config())
    >>> workflow.run("Résume ce paragraphe.").final_state
    'deployed'
    """
    return Orchestrator(config, **options)


def example_config() -> Path:
    """Path of the reference workflow shipped with the package (no key, no model).

    Keyword router, ``echo`` executors and a declared ``approve_all`` reviewer: it runs
    as is, to try the API. ``petri-decide init`` writes a commented copy to edit.

    Example:
        >>> from petri_decide import example_config, load_config
        >>> example_config().name
        'workflow.yaml'
        >>> [point.name for point in load_config(example_config()).points]
        ['tri']
    """
    return Path(str(resources.files("petri_decide").joinpath("templates", "workflow.yaml")))
