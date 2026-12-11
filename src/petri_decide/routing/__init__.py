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
from .gliner import GlinerOnnxRouter, GlinerRouter, clear_shared_models
from .keyword import KeywordRouter
from .labels import LabelSpec, Router
from .point import FALLBACK, Constraint, DecisionPoint, Example
from .strands_decider import StrandsDeciderRouter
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
