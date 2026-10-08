"""Points d'entrée les plus courts : ``load`` et ``example_config``."""

from __future__ import annotations

from importlib import resources
from pathlib import Path
from typing import Any

from .config import WorkflowConfig
from .orchestrator import Orchestrator


def load(config: str | Path | dict[str, Any] | WorkflowConfig, **options: Any) -> Orchestrator:
    """Charge un workflow, le **prouve**, et renvoie l'orchestrateur prêt à ``run``.

    Équivaut à ``Orchestrator(config, **options)`` ; ``options`` reprend les mêmes
    paramètres (``executors``, ``checkpoints``, ``audit``, ``retention``...).

    >>> import petri_decide
    >>> workflow = petri_decide.load(petri_decide.example_config())
    >>> workflow.run("Résume ce paragraphe.").final_state
    'deployed'
    """
    return Orchestrator(config, **options)


def example_config() -> Path:
    """Chemin du workflow de référence fourni avec le paquet (sans clé ni modèle).

    Routeur par mots-clés, exécutants ``echo`` et relecteur ``approve_all`` déclaré : il
    tourne tel quel, pour essayer l'API. ``petri-decide init`` en écrit une copie
    commentée à modifier.

    Example:
        >>> from petri_decide import example_config, load_config
        >>> example_config().name
        'workflow.yaml'
        >>> [point.name for point in load_config(example_config()).points]
        ['tri']
    """
    return Path(str(resources.files("petri_decide").joinpath("templates", "workflow.yaml")))
