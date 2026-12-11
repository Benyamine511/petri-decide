"""Routing: labels, decision gate, provided routers and calibration."""

from .adjust import LabelBias, adjust_probabilities
from .calibration import (
    MIN_RELIABLE_ROUTED,
    LabeledSample,
    TauRow,
    TemperatureFit,
    calibrate_conformal,
    evaluate_gate,
    fit_label_bias,
    fit_temperature,
    load_labeled,
    load_texts,
    recommend_tau,
    sweep_tau,
    wilson_lower_bound,
)
from .conformal import (
    ConformalCalibration,
    ConformalReport,
    conformal_quantile,
    evaluate_conformal,
    fit_conformal,
)
from .detectors import BUILTIN_DETECTORS, Detector, detect_pii
from .entities import GlinerEntitiesDetector
from .evaluation import EvalCase, RoutingEvaluation, evaluate_routing, load_evaluation
from .factory import build_router
from .gate import Decision, DecisionGate, Reason
from .gliner import GlinerOnnxRouter, GlinerRouter
from .gliner import clear_shared_models as _clear_gliner_models
from .keyword import KeywordRouter
from .labels import LabelSpec, Router
from .point import FALLBACK, Constraint, DecisionPoint, Example
from .strands_decider import StrandsDeciderRouter
from .strands_decider import clear_shared_models as _clear_strands_models
from .token_pii import TokenPiiDetector

__all__ = [
    "BUILTIN_DETECTORS",
    "FALLBACK",
    "MIN_RELIABLE_ROUTED",
    "ConformalCalibration",
    "ConformalReport",
    "Constraint",
    "Decision",
    "DecisionGate",
    "DecisionPoint",
    "Detector",
    "EvalCase",
    "Example",
    "GlinerEntitiesDetector",
    "GlinerOnnxRouter",
    "GlinerRouter",
    "KeywordRouter",
    "LabelBias",
    "LabelSpec",
    "LabeledSample",
    "Reason",
    "Router",
    "RoutingEvaluation",
    "StrandsDeciderRouter",
    "TauRow",
    "TemperatureFit",
    "TokenPiiDetector",
    "adjust_probabilities",
    "build_router",
    "calibrate_conformal",
    "clear_shared_models",
    "conformal_quantile",
    "detect_pii",
    "evaluate_conformal",
    "evaluate_gate",
    "evaluate_routing",
    "fit_conformal",
    "fit_label_bias",
    "fit_temperature",
    "load_evaluation",
    "load_labeled",
    "load_texts",
    "recommend_tau",
    "sweep_tau",
    "wilson_lower_bound",
]


def clear_shared_models() -> None:
    """Forget every shared model of the routing package (reloaded on next use).

    The GLiNER models (``gliner`` and ``gliner-onnx`` routers, ``gliner-entities``) and
    the ``token-pii`` models, and, since the 0.8.0 reviews (RevueCode RC-08), the Strands
    Decider engines of the ``strands-decider`` router, dropped even if a router still
    holds them. A GLiNER or ``token-pii`` model still held by a router or a detector is
    freed when that object is released.
    """
    _clear_gliner_models()
    _clear_strands_models()
