"""Routage : labels, porte de décision, routeurs fournis et calibration."""

from .adjust import LabelBias, adjust_probabilities
from .calibration import (
    LabeledSample,
    TauRow,
    TemperatureFit,
    calibrate_conformal,
    evaluate_gate,
    fit_label_bias,
    fit_temperature,
    load_labeled,
    load_texts,
    sweep_tau,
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
from .factory import build_router
from .gate import Decision, DecisionGate
from .gliner import GlinerOnnxRouter, GlinerRouter, clear_shared_models
from .keyword import KeywordRouter
from .labels import LabelSpec, Router
from .point import FALLBACK, Constraint, DecisionPoint, Example

__all__ = [
    "BUILTIN_DETECTORS",
    "FALLBACK",
    "ConformalCalibration",
    "ConformalReport",
    "Constraint",
    "Decision",
    "DecisionGate",
    "DecisionPoint",
    "Detector",
    "Example",
    "GlinerEntitiesDetector",
    "GlinerOnnxRouter",
    "GlinerRouter",
    "KeywordRouter",
    "LabelBias",
    "LabelSpec",
    "LabeledSample",
    "Router",
    "TauRow",
    "TemperatureFit",
    "adjust_probabilities",
    "build_router",
    "calibrate_conformal",
    "clear_shared_models",
    "conformal_quantile",
    "detect_pii",
    "evaluate_conformal",
    "evaluate_gate",
    "fit_conformal",
    "fit_label_bias",
    "fit_temperature",
    "load_labeled",
    "load_texts",
    "sweep_tau",
]
