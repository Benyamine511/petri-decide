"""petri-decide: verifiable agent orchestration.

Control flow is a Petri net **proven** before execution; routing is decided by a local,
non-generative classifier (GLiNER2.5-Decide) behind a safe decision gate; every step is
audited without raw data.

Quick start (no key, no model):

>>> import petri_decide
>>> workflow = petri_decide.load(petri_decide.example_config())
>>> result = workflow.run("Compare les offres A et B et recommande la meilleure.")
>>> print(result.final_state, " > ".join(result.path))
deployed route_llm > run_llm > approve

``load`` accepts a ``.yaml``/``.json`` path, a ``dict`` or a ``WorkflowConfig``;
``petri-decide init my-project`` creates a starter project, ``petri-decide doctor``
diagnoses it. The reference workflow routes French requests (its labels and examples
were measured on French data).
"""

import logging

from ._entry import example_config, load
from ._version import __version__
from .audit import (
    AuditEvent,
    AuditSink,
    AuditVerification,
    DbApiAuditSink,
    FileMode,
    JsonlAuditSink,
    MemoryAuditSink,
    MetricsSink,
    OtelObserver,
    RunStatus,
    verify_audit,
)
from .config import WorkflowConfig, load_config
from .errors import (
    AutoApprovalWarning,
    BudgetExceeded,
    BudgetExceededError,
    CheckpointError,
    CheckpointIntegrityWarning,
    ConfigError,
    ContractViolation,
    ContractViolationError,
    EgressBlocked,
    EgressBlockedError,
    ExecutionError,
    MalformedInput,
    MalformedInputError,
    NotExecuted,
    NotExecutedError,
    OutcomeUnknown,
    OutcomeUnknownError,
    PetriDecideError,
    ReceiptError,
    RunError,
    RunLockedError,
    SupplyChainWarning,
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
from .execution.idempotency import (
    FileReceiptStore,
    Idempotent,
    MemoryReceiptStore,
    Receipt,
    ReceiptStore,
)
from .human import ApproveAll, HumanPolicy, Interactive, RejectAll, RejectIfMatches
from .orchestrator import BUILTIN_HOOKS, Orchestrator, Result, normalize_whitespace
from .persistence import CheckpointStore, FileCheckpointStore, MemoryCheckpointStore
from .routing import (
    ConformalCalibration,
    ConformalReport,
    Decision,
    DecisionGate,
    DecisionPoint,
    GlinerEntitiesDetector,
    GlinerOnnxRouter,
    GlinerRouter,
    KeywordRouter,
    LabelBias,
    LabelSpec,
    Reason,
    Router,
    StrandsDeciderRouter,
    TokenPiiDetector,
    calibrate_conformal,
    evaluate_conformal,
    evaluate_gate,
    fit_conformal,
    fit_label_bias,
    fit_temperature,
    load_labeled,
    recommend_tau,
    sweep_tau,
    wilson_lower_bound,
)
from .verify import VerificationReport, verify_net

# Library logging convention: the package logger never prints anything by itself; the
# application decides (``logging.basicConfig`` or its own handlers).
logging.getLogger(__name__).addHandler(logging.NullHandler())

__all__ = [
    "BUILTIN_HOOKS",
    "ApproveAll",
    "AuditEvent",
    "AuditSink",
    "AuditVerification",
    "AutoApprovalWarning",
    "BudgetExceeded",
    "BudgetExceededError",
    "CheckpointError",
    "CheckpointIntegrityWarning",
    "CheckpointStore",
    "ConfigError",
    "ConformalCalibration",
    "ConformalReport",
    "ContractViolation",
    "ContractViolationError",
    "DbApiAuditSink",
    "Decision",
    "DecisionGate",
    "DecisionPoint",
    "EchoExecutor",
    "EgressBlocked",
    "EgressBlockedError",
    "ExecutionError",
    "Executor",
    "FileCheckpointStore",
    "FileMode",
    "FileReceiptStore",
    "GlinerEntitiesDetector",
    "GlinerOnnxRouter",
    "GlinerRouter",
    "HumanPolicy",
    "Idempotent",
    "Interactive",
    "JsonlAuditSink",
    "KeywordRouter",
    "LabelBias",
    "LabelSpec",
    "MalformedInput",
    "MalformedInputError",
    "MemoryAuditSink",
    "MemoryCheckpointStore",
    "MemoryReceiptStore",
    "MetricsSink",
    "NotExecuted",
    "NotExecutedError",
    "OpenAICompatible",
    "Orchestrator",
    "OtelObserver",
    "Outcome",
    "OutcomeUnknown",
    "OutcomeUnknownError",
    "PetriDecideError",
    "PydanticAIExecutor",
    "PythonExecutor",
    "Reason",
    "Receipt",
    "ReceiptError",
    "ReceiptStore",
    "RejectAll",
    "RejectIfMatches",
    "Result",
    "Router",
    "RunError",
    "RunLockedError",
    "RunStatus",
    "Secret",
    "StrandsDeciderRouter",
    "SupplyChainWarning",
    "Task",
    "TaskView",
    "TokenPiiDetector",
    "VerificationError",
    "VerificationReport",
    "WorkflowConfig",
    "__version__",
    "calibrate_conformal",
    "evaluate_conformal",
    "evaluate_gate",
    "example_config",
    "fit_conformal",
    "fit_label_bias",
    "fit_temperature",
    "load",
    "load_config",
    "load_labeled",
    "normalize_whitespace",
    "recommend_tau",
    "sweep_tau",
    "verify_audit",
    "verify_net",
    "wilson_lower_bound",
]
