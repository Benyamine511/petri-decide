"""0.8.1 (audit point 6): ``strands-decider``, shared engine, failed loads and ``doctor``.

- ``clear_shared_models()`` freed the engines only once: a router created before the call
  kept its (emptied) slot, reloaded the model into it, and the next clear no longer saw
  that copy (two copies of a ~10 GB model, one of them out of reach).
- A failed load (download, hash, missing file) was retried on every request, and
  ``petri-decide run`` ended with exit code 0 and nothing on stderr although every request
  had gone to review on ``router_error``.
- ``doctor`` printed a check mark for the router without looking at the base model.
"""

# ruff: noqa: F811 (the fixtures of test_strands_decider, imported, are parameters)
from __future__ import annotations

import gc
import io
import json
import weakref
from pathlib import Path
from typing import Any

import pytest
import yaml

from petri_decide import ConfigError, Orchestrator
from petri_decide.cli import main
from petri_decide.doctor import diagnose
from petri_decide.routing import clear_shared_models, strands_decider
from test_strands_decider import (  # noqa: F401 (fixtures)
    LABELS,
    _fresh,
    checkpoint,
    config,
    fakes,
)


def _router(tmp_path: Path, **options: Any) -> strands_decider.StrandsDeciderRouter:
    return strands_decider.StrandsDeciderRouter(
        str(checkpoint(tmp_path / "ck")), base_sha256={}, **options
    )


def _ask(router: strands_decider.StrandsDeciderRouter) -> None:
    router.probabilities("demande auto", LABELS, "q")


def _live_engines() -> int:
    return sum(1 for entry in strands_decider._SHARED.values() if entry.value is not None)


# -- 1. clear_shared_models(): every copy is freed, every time ----------------------------------


def test_router_reused_after_a_clear_reloads_into_the_shared_cache(fakes, tmp_path):
    old = _router(tmp_path)
    _ask(old)
    clear_shared_models()
    assert not old.loaded
    _ask(old)  # the old instance is reused: it reloads...
    fresh = strands_decider.StrandsDeciderRouter(old.model, base_sha256={})
    _ask(fresh)  # ...and a new router of the same checkpoint finds that copy
    assert len(fakes.loads) == 2, "a third copy of the model was loaded"
    assert old.loaded and fresh.loaded
    assert _live_engines() == 1


def test_a_second_clear_frees_the_copy_reloaded_by_an_old_router(fakes, tmp_path):
    old = _router(tmp_path)
    _ask(old)
    clear_shared_models()
    _ask(old)
    clear_shared_models()  # 2nd clear: used to miss the copy held by ``old``
    assert not old.loaded
    assert _live_engines() == 0


def test_n_clears_free_every_copy_in_memory(fakes, tmp_path):
    router = _router(tmp_path)
    references = []
    for _ in range(4):
        _ask(router)
        references.append(weakref.ref(fakes.loads[-1]))
        clear_shared_models()
    fakes.loads.clear()  # the fake keeps its engines alive for the assertions
    gc.collect()
    assert [ref() for ref in references] == [None] * 4
    assert not router.loaded


def test_unshared_router_keeps_its_own_engine_through_a_clear(fakes, tmp_path):
    own = _router(tmp_path, shared=False)
    _ask(own)
    clear_shared_models()  # only the shared engines are forgotten
    assert own.loaded
    _ask(own)
    assert len(fakes.loads) == 1


# -- 2. a failed load is remembered, announced once ---------------------------------------------


def _broken_hub_router(fakes) -> strands_decider.StrandsDeciderRouter:
    # the fake hub has no snapshot for this repository: the download fails
    return strands_decider.StrandsDeciderRouter("someone/decider", revision="a" * 40)


def test_failed_load_is_not_retried_on_each_request(fakes):
    router = _broken_hub_router(fakes)
    for _ in range(3):
        with pytest.raises(ConfigError, match="cannot get someone/decider"):
            _ask(router)
    assert len(fakes.downloads) == 1, "the download was retried on each request"
    assert not router.loaded


def test_failed_load_is_remembered_by_every_router_of_the_checkpoint(fakes):
    one, two = _broken_hub_router(fakes), _broken_hub_router(fakes)
    for router in (one, two, one):
        with pytest.raises(ConfigError, match="someone/decider"):
            _ask(router)
    assert len(fakes.downloads) == 1


def test_clear_shared_models_forgets_the_failure(fakes, tmp_path):
    router = _broken_hub_router(fakes)
    with pytest.raises(ConfigError, match="someone/decider"):
        _ask(router)
    clear_shared_models()
    fakes.snapshots["someone/decider"] = checkpoint(tmp_path / "now-available")
    router.sha256 = {}  # (no pin for this fake checkpoint)
    router.base_sha256 = {}
    _ask(router)
    assert router.loaded and len(fakes.downloads) == 2


def test_failed_load_warns_once_on_stderr_without_secrets(fakes, capsys, monkeypatch):
    monkeypatch.setenv("HF_TOKEN", "hf_secret_token_value")
    router = _broken_hub_router(fakes)
    for _ in range(3):
        with pytest.raises(ConfigError, match="someone/decider"):
            _ask(router)
    err = capsys.readouterr().err
    assert err.count("strands-decider") >= 1
    assert err.count("could not be loaded") == 1, err
    assert "someone/decider" in err and "router_error" in err
    assert "hf_secret_token_value" not in err
    assert capsys.readouterr().err == ""


def test_orchestrator_runs_do_not_retry_the_load(fakes, tmp_path):
    cfg = config({"type": "strands-decider", "model": "someone/decider", "revision": "a" * 40})
    with Orchestrator(cfg, require_verified=False) as orchestrator:
        results = [orchestrator.run(f"demande {i}") for i in range(3)]
    assert len(fakes.downloads) == 1
    assert all(r.decisions[0].reason == "router_error" for r in results)
    assert orchestrator.stats["router_errors"] == 3


# -- CLI: the summary names the router errors ---------------------------------------------------


def _run_cli(tmp_path: Path, router: dict[str, Any], n: int = 3):
    path = tmp_path / "w.yaml"
    path.write_text(yaml.safe_dump(config(router), allow_unicode=True), encoding="utf-8")
    requests = tmp_path / "in.jsonl"
    requests.write_text(
        "\n".join(json.dumps({"text": f"demande {i}"}) for i in range(n)) + "\n", encoding="utf-8"
    )
    out, err = io.StringIO(), io.StringIO()
    code = main(
        [
            "run",
            str(path),
            str(requests),
            "--out",
            str(tmp_path / "o.jsonl"),
            "--allow-approve-all",
        ],
        out=out,
        err=err,
    )
    return code, out.getvalue(), err.getvalue()


def test_cli_run_reports_router_errors_on_stderr(fakes, tmp_path):
    code, out, err = _run_cli(
        tmp_path, {"type": "strands-decider", "model": "someone/decider", "revision": "a" * 40}
    )
    assert code == 0  # the existing contract: the runs did finish (fallback)
    assert "3/3 runs finished" in out
    assert "3/3 request(s)" in err and "router_error" in err, err
    assert "--load-models" in err or "doctor" in err
    assert len(fakes.downloads) == 1


def test_cli_run_is_silent_when_the_router_works(fakes, tmp_path):
    directory = str(checkpoint(tmp_path / "ck"))
    code, out, err = _run_cli(
        tmp_path, {"type": "strands-decider", "model": directory, "base_sha256": {}}
    )
    assert code == 0 and "3/3 runs finished" in out
    assert "router_error" not in err


# -- 3. doctor: the base model is not claimed as checked ----------------------------------------


def _doctor(tmp_path: Path, router: dict[str, Any], monkeypatch) -> list[tuple[str, str, str]]:
    path = tmp_path / "w.yaml"
    path.write_text(yaml.safe_dump(config(router), allow_unicode=True), encoding="utf-8")
    monkeypatch.setattr("petri_decide.doctor._missing_modules", lambda extra: [])
    return [(c.name, c.status, c.message) for c in diagnose(path).checks]


def test_doctor_does_not_claim_the_base_model_is_available(fakes, tmp_path, monkeypatch):
    monkeypatch.setattr(
        "petri_decide.doctor._hf_cached", lambda model: model != "Qwen/Qwen3.5-2B-Base"
    )
    lines = _doctor(tmp_path, {"type": "strands-decider"}, monkeypatch)
    base = [(s, m) for n, s, m in lines if "Qwen/Qwen3.5-2B-Base" in m and n.startswith("router")]
    assert base, lines
    status, message = base[0]
    assert status == "warn" and "not in the local cache" in message, base
    assert not any(s == "ok" and "Qwen" in m and n.startswith("router") for n, s, m in lines), lines


def test_doctor_reports_base_model_present_in_the_cache(fakes, tmp_path, monkeypatch):
    monkeypatch.setattr("petri_decide.doctor._hf_cached", lambda model: True)
    lines = _doctor(tmp_path, {"type": "strands-decider"}, monkeypatch)
    base = [(s, m) for n, s, m in lines if "Qwen/Qwen3.5-2B-Base" in m and n.startswith("router")]
    assert base and base[0][0] == "ok" and "hashes" in base[0][1], lines


def test_doctor_says_when_the_base_model_cannot_be_checked(fakes, tmp_path, monkeypatch):
    monkeypatch.setattr("petri_decide.doctor._hf_cached", lambda model: None)
    lines = _doctor(tmp_path, {"type": "strands-decider"}, monkeypatch)
    base = [(s, m) for n, s, m in lines if "Qwen/Qwen3.5-2B-Base" in m and n.startswith("router")]
    assert base and base[0][0] == "info" and "not checkable" in base[0][1], lines


def test_doctor_custom_hub_checkpoint_base_is_not_verified(fakes, tmp_path, monkeypatch):
    monkeypatch.setattr("petri_decide.doctor._hf_cached", lambda model: True)
    lines = _doctor(
        tmp_path,
        {"type": "strands-decider", "model": "someone/decider", "revision": "a" * 40},
        monkeypatch,
    )
    texts = [(s, m) for n, s, m in lines if n.startswith("router") and "base model" in m]
    assert texts and texts[0][0] == "info" and "not verified" in texts[0][1], lines
