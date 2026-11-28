"""Second round of 0.5.1 (Tests T2-5): branches never executed, gate.py back to 100 %.

Each test checks a behaviour (not only a line): lock of a router that cannot be weakly
referenced, HTTP messages 408/413, doctor checks on an old Python or without PyYAML…
"""

from __future__ import annotations

import sys
import threading
from types import SimpleNamespace

from petri_decide import doctor
from petri_decide.execution.http_errors import explain_http_error
from petri_decide.routing.gate import router_lock


class _SlotRouter:
    __slots__ = ()  # no __weakref__: cannot be a key of the WeakKeyDictionary


def test_router_without_weakref_still_gets_one_lock_per_instance():
    first, second = _SlotRouter(), _SlotRouter()
    lock = router_lock(first)
    assert router_lock(first) is lock  # same instance: same lock
    assert router_lock(second) is not lock
    assert isinstance(lock, type(threading.Lock()))


def test_http_408_and_413_say_what_to_do():
    timeout = explain_http_error(408, url="http://x/v1", model="m")
    assert (
        timeout
        == "HTTP 408 from http://x/v1: the server gave up on the request (server-side timeout); retry"
    )
    big = explain_http_error(413, url=None, model="m")
    assert big == "HTTP 413: request too large; shorten the text sent"


def test_installed_is_false_for_an_invalid_module_name():
    assert doctor._installed("") is False  # find_spec raises ValueError
    assert doctor._installed("json") is True


def test_doctor_reports_a_python_too_old(monkeypatch):
    monkeypatch.setattr(doctor, "MIN_PYTHON", (99, 0))
    report = doctor.DoctorReport()
    doctor._check_python(report)
    python = [c for c in report.checks if c.name == "python"]
    assert python[0].status == "error" and "requires ≥ 99.0" in python[0].message


def test_doctor_reports_pyyaml_missing(monkeypatch):
    monkeypatch.setattr(doctor, "_installed", lambda module: module != "yaml")
    report = doctor.DoctorReport()
    doctor._check_python(report)
    pyyaml = [c for c in report.checks if c.name == "pyyaml"]
    assert pyyaml[0].status == "error" and "pip install pyyaml" in pyyaml[0].message


def test_doctor_pydantic_ai_without_base_url_lets_the_provider_read_the_key():
    report = doctor.DoctorReport()
    doctor._check_key(report, "agent", {"type": "pydantic-ai", "model": "mistral:small"})
    assert [(c.name, c.status) for c in report.checks] == [("executor agent", "info")]
    assert "key read by the provider itself" in report.checks[0].message


def test_compare_quantized_only_for_gliner_onnx(tmp_path):
    report = doctor.DoctorReport()
    doctor._compare_quantized(report, SimpleNamespace(name="p"), "gliner", tmp_path)
    assert [(c.name, c.status) for c in report.checks] == [("router p", "info")]
    assert "only for gliner-onnx" in report.checks[0].message


def test_hf_cache_unknown_without_huggingface_hub(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "huggingface_hub", None)  # import → ImportError
    assert doctor._hf_cached("org/model-absent") is None
    assert doctor._hf_cached(str(tmp_path)) is True  # a local path is always "cached"


def test_hf_cache_unreadable_counts_as_not_cached(monkeypatch):
    def broken():
        raise OSError("cache unreadable")

    monkeypatch.setitem(sys.modules, "huggingface_hub", SimpleNamespace(scan_cache_dir=broken))
    assert doctor._hf_cached("org/model") is False


def test_hf_cache_finds_a_cached_repo(monkeypatch):
    repos = [SimpleNamespace(repo_id="org/other"), SimpleNamespace(repo_id="org/model")]
    hub = SimpleNamespace(scan_cache_dir=lambda: SimpleNamespace(repos=repos))
    monkeypatch.setitem(sys.modules, "huggingface_hub", hub)
    assert doctor._hf_cached("org/model") is True
    assert doctor._hf_cached("org/missing") is False
