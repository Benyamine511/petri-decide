"""petri-decide : orchestration d'agents vérifiable.

Le contrôle est un réseau de Petri **prouvé** avant exécution ; le routage est
décidé par un classifieur local non génératif (GLiNER2.5-Decide) derrière une
porte de décision sûre ; chaque pas est audité sans données brutes.

Démarrage rapide :

.. code-block:: python

    from petri_decide import Orchestrator

    orch = Orchestrator("workflow.yaml")
    result = orch.run("Compare les offres A et B et recommande la meilleure.")
    print(result.final_state, result.path)
"""

from ._version import __version__
from .audit import (
    AuditEvent,
    AuditSink,
    AuditVerification,
    DbApiAuditSink,
    JsonlAuditSink,
    MemoryAuditSink,
    OtelObserver,
    verify_audit,
)
from .config import WorkflowConfig, load_config
from .errors import (
    BudgetExceeded,
    CheckpointError,
    ConfigError,
    ContractViolation,
    ExecutionError,
    MalformedInput,
    PetriDecideError,
    RunError,
    RunLockedError,
    VerificationError,
)
from .execution import (
    EchoExecutor,
    Executor,
    OpenAICompatible,
    Outcome,
    PydanticAIExecutor,
    PythonExecutor,
    Secret,
    Task,
    TaskView,
)
from .human import ApproveAll, HumanPolicy, Interactive, RejectAll, RejectIfMatches
from .orchestrator import BUILTIN_HOOKS, Orchestrator, Result, normalize_whitespace
from .persistence import CheckpointStore, FileCheckpointStore, MemoryCheckpointStore
from .routing import (
    ConformalCalibration,
    Decision,
    DecisionGate,
    DecisionPoint,
    GlinerOnnxRouter,
    GlinerRouter,
    KeywordRouter,
    LabelSpec,
    Router,
    calibrate_conformal,
    evaluate_conformal,
    fit_conformal,
    sweep_tau,
)
from .verify import VerificationReport, verify_net

__all__ = [
    "BUILTIN_HOOKS",
    "ApproveAll",
    "AuditEvent",
    "AuditSink",
    "AuditVerification",
    "BudgetExceeded",
    "CheckpointError",
    "CheckpointStore",
    "ConfigError",
    "ConformalCalibration",
    "ContractViolation",
    "DbApiAuditSink",
    "Decision",
    "DecisionGate",
    "DecisionPoint",
    "EchoExecutor",
    "ExecutionError",
    "Executor",
    "FileCheckpointStore",
    "GlinerOnnxRouter",
    "GlinerRouter",
    "HumanPolicy",
    "Interactive",
    "JsonlAuditSink",
    "KeywordRouter",
    "LabelSpec",
    "MalformedInput",
    "MemoryAuditSink",
    "MemoryCheckpointStore",
    "OpenAICompatible",
    "Orchestrator",
    "OtelObserver",
    "Outcome",
    "PetriDecideError",
    "PydanticAIExecutor",
    "PythonExecutor",
    "RejectAll",
    "RejectIfMatches",
    "Result",
    "Router",
    "RunError",
    "RunLockedError",
    "Secret",
    "Task",
    "TaskView",
    "VerificationError",
    "VerificationReport",
    "WorkflowConfig",
    "__version__",
    "calibrate_conformal",
    "evaluate_conformal",
    "fit_conformal",
    "load_config",
    "normalize_whitespace",
    "sweep_tau",
    "verify_audit",
    "verify_net",
]
