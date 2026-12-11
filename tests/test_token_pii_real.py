"""TP-10: the built-in ``token-pii`` detector, real model, on the 1556-text protocol of the
0.6.0 PII study (360 texts with personal data, 1156 clean texts, 265 of them SecOps).

Skipped unless ``PETRI_TOKEN_PII_CORPUS`` names the JSONL corpus (``corpus``, ``text`` per
line; not shipped: it holds study data) and the model is in the Hugging Face cache (run with
``HF_HUB_OFFLINE=1``: nothing is downloaded). Expected, from the study (``fr-search``):
int8 ONNX at 0.5 → 310/360, transformers fp32 → 312/360; 1/265 SecOps FP; 20 or 19/1156 FP.
``PETRI_TOKEN_PII_REPORT`` (optional) receives the counts and latencies as JSON.
"""

from __future__ import annotations

import json
import os
import platform
import statistics
import time
import tomllib
from collections import Counter
from pathlib import Path

import pytest

from petri_decide.routing import token_pii

CORPUS = os.environ.get("PETRI_TOKEN_PII_CORPUS", "")
CLEAN = ("secops_benign", "pii_clean", "intent", "benign_tricky")
# backend: (study recall, study total clean FP)
STUDY = {"onnx": (310, 20), "transformers": (312, 19)}


def test_the_model_marker_is_registered():
    root = Path(__file__).resolve().parents[1]
    markers = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["tool"][
        "pytest"
    ]["ini_options"]["markers"]
    assert any(marker.startswith("model:") for marker in markers)


def _use_environment_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    """Point huggingface_hub at the cache and offline mode of the environment: its
    constants are read once, at import, possibly by an earlier test with another value."""
    constants = pytest.importorskip("huggingface_hub.constants")
    home = os.environ.get("HF_HOME", str(Path("~/.cache/huggingface").expanduser()))
    cache = os.environ.get("HF_HUB_CACHE", str(Path(home) / "hub"))
    monkeypatch.setattr(constants, "HF_HUB_CACHE", cache)
    offline = os.environ.get("HF_HUB_OFFLINE", "").lower() in {"1", "true", "yes", "on"}
    monkeypatch.setattr(constants, "HF_HUB_OFFLINE", offline)


def _cached(backend: str) -> bool:
    hub = pytest.importorskip("huggingface_hub")
    files = token_pii.DEFAULT_SHA256[backend]
    prefix = "int8/" if backend == "onnx" else ""
    for name in files:
        path = prefix + name if name.endswith(".onnx") else name
        hit = hub.try_to_load_from_cache(
            token_pii.DEFAULT_MODEL, path, revision=token_pii.DEFAULT_REVISION
        )
        if not isinstance(hit, str):
            return False
    return True


@pytest.mark.model
@pytest.mark.parametrize("backend", ["onnx", "transformers"])
def test_study_numbers_on_the_real_model(backend, monkeypatch):
    if not CORPUS or not Path(CORPUS).is_file():
        pytest.skip("PETRI_TOKEN_PII_CORPUS (1556-text corpus) not set")
    modules = (
        ("onnxruntime", "tokenizers", "numpy") if backend == "onnx" else ("transformers", "torch")
    )
    for module in modules:
        pytest.importorskip(module)
    _use_environment_cache(monkeypatch)
    if not _cached(backend):
        pytest.skip(f"{token_pii.DEFAULT_MODEL} ({backend}) not in the Hugging Face cache")
    rows = [json.loads(line) for line in Path(CORPUS).read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 1556
    detector = token_pii.TokenPiiDetector(backend=backend, threads=4, shared=False)
    started = time.perf_counter()
    detector.load()  # sha256 of every file checked here (pinned preset)
    load_s = time.perf_counter() - started
    flagged: Counter[str] = Counter()
    seconds = []
    for row in rows:
        started = time.perf_counter()
        hit = detector(row["text"])
        seconds.append(time.perf_counter() - started)
        flagged[row["corpus"]] += hit
    recall, fp_total = flagged["recall"], sum(flagged[c] for c in CLEAN)
    report = {
        "backend": backend,
        "python": platform.python_version(),
        "env": os.environ.get("PETRI_MATRIX_VENV", ""),
        "recall": recall,
        "n_recall": 360,
        "fp": {c: flagged[c] for c in CLEAN},
        "fp_total": fp_total,
        "n_clean": 1156,
        "poc_variants": flagged["poc_variants"],
        "load_s": round(load_s, 2),
        "median_ms": round(1000 * statistics.median(seconds), 1),
        "p95_ms": round(1000 * sorted(seconds)[int(0.95 * len(seconds))], 1),
    }
    if os.environ.get("PETRI_TOKEN_PII_REPORT"):
        with Path(os.environ["PETRI_TOKEN_PII_REPORT"]).open("a", encoding="utf-8") as out:
            out.write(json.dumps(report) + "\n")
    expected_recall, expected_fp = STUDY[backend]
    assert abs(recall - expected_recall) <= 3, report
    assert flagged["secops_benign"] <= 2, report
    assert fp_total <= expected_fp + 3, report


def test_the_cache_comes_from_the_environment_even_if_frozen_earlier(tmp_path, monkeypatch):
    """TP-12: an earlier test (test_doctor) may import huggingface_hub with another
    HF_HUB_CACHE; its constants are then frozen for the worker, and the real test was
    skipped as "not in the cache" (3.12 [token-pii] run of the matrix)."""
    constants = pytest.importorskip("huggingface_hub.constants")
    monkeypatch.setattr(constants, "HF_HUB_CACHE", str(tmp_path / "empty"))
    monkeypatch.delenv("HF_HUB_CACHE", raising=False)
    monkeypatch.setenv("HF_HOME", str(tmp_path / "home"))
    _use_environment_cache(monkeypatch)
    assert str(tmp_path / "home" / "hub") == constants.HF_HUB_CACHE
    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path / "direct"))
    _use_environment_cache(monkeypatch)
    assert str(tmp_path / "direct") == constants.HF_HUB_CACHE
