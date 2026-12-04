"""0.6.0: concurrency, observability and lifecycle (RevueCode M3, M5, M6, m3, m4, m5, m9, S7).

Red on 0.5.0:

* M3: one lock per *point*: a non thread-safe router shared by two points was called
  concurrently, while a thread-safe router (onnxruntime) was serialized twice;
* M5: a failing router, executor or hook sent the traffic to the fallback without a log
  line nor a counter;
* M6: a fatal failure in a parallel batch raised without tracing the failure nor the
  executions of the same batch that really ran; a human policy that raised escaped raw;
* m3: a new thread pool per batch step; m4: the JSONL file was reopened and synced at
  every event, and the orchestrator never closed its sinks; m5: the retention purge ran
  in the request thread; m9: the CLI read a private attribute; S7: ``run_many``
  materialized every input, ``shared_examples`` was quadratic, and the keyed gate hashed
  the content with SHA-256 for nothing.
"""

from __future__ import annotations

import ast
import json
import logging
import os
import sys
import threading
import time
from pathlib import Path

import pytest

from helpers import TEMPLATE, FixedRouter, base_config, fan_config
from petri_decide import (
    DecisionGate,
    DecisionPoint,
    GlinerOnnxRouter,
    JsonlAuditSink,
    KeywordRouter,
    LabelSpec,
    MemoryAuditSink,
    MemoryCheckpointStore,
    Orchestrator,
    RunError,
)
from petri_decide.routing import gliner
from petri_decide.routing.calibration import LabeledSample, shared_examples

ROOT = Path(__file__).resolve().parents[1]
KEY = "test-audit-key-0123456789abcdef"  # test value, not a secret
COMPLEX = "Compare les offres A et B et recommande la meilleure."
SIMPLE = "Résume ce paragraphe."
LABELS = (LabelSpec("a", "t_a"), LabelSpec("b", "t_b"))


def _point(name: str) -> DecisionPoint:
    return DecisionPoint(
        name=name,
        source="request",
        labels=(LabelSpec("a", f"{name}_a"), LabelSpec("b", f"{name}_b")),
        fallback=f"{name}_b",
        tau=0.5,
        detectors=(),
    )


class _Overlap:
    """Router that records how many calls run at the same time."""

    def __init__(self) -> None:
        self.active = 0
        self.peak = 0
        self._lock = threading.Lock()

    def probabilities(self, text, labels, instruction):
        with self._lock:
            self.active += 1
            self.peak = max(self.peak, self.active)
        time.sleep(0.05)
        with self._lock:
            self.active -= 1
        return {"a": 0.9, "b": 0.1}


def _in_threads(*calls) -> None:
    errors: list[BaseException] = []

    def wrap(call):
        try:
            call()
        except BaseException as exc:  # noqa: BLE001 (re-raised below)
            errors.append(exc)

    threads = [threading.Thread(target=wrap, args=(c,)) for c in calls]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    if errors:
        raise errors[0]


# -- M3: the lock belongs to the router ----------------------------------------------------


def test_router_shared_by_two_points_is_never_called_concurrently():
    router = _Overlap()
    first, second = DecisionGate(_point("p1"), router, {}), DecisionGate(_point("p2"), router, {})
    _in_threads(*(lambda g=g: g.decide("texte") for g in (first, second) * 3))
    assert router.peak == 1


def test_thread_safe_router_is_not_serialized_by_the_gate():
    barrier = threading.Barrier(2, timeout=3)

    class Parallel:
        thread_safe = True

        def probabilities(self, text, labels, instruction):
            barrier.wait()  # both calls must be inside at the same time
            return {"a": 0.9, "b": 0.1}

    gate = DecisionGate(_point("p"), Parallel(), {})
    _in_threads(lambda: gate.decide("x"), lambda: gate.decide("y"))


def test_provided_routers_declare_their_thread_safety():
    assert KeywordRouter().thread_safe is True
    assert GlinerOnnxRouter.thread_safe is True
    assert gliner.GlinerRouter.thread_safe is True  # serialized internally (PyTorch)


ONNX_RUNTIME = """
import threading
BARRIER = threading.Barrier(2, timeout=3)
STATE = {"active": 0, "peak": 0}
LOCK = threading.Lock()

class Task:
    def __init__(self, name, labels, instruction=None, exclusive=True, examples=None):
        self.name, self.labels = name, labels

class GlinerOnnx:
    def __init__(self, model, tokenizer, threads=None):
        pass
    def probabilities(self, text, tasks):
        with LOCK:
            STATE["active"] += 1
            STATE["peak"] = max(STATE["peak"], STATE["active"])
        if text == "barrier":
            BARRIER.wait()
        else:
            import time
            time.sleep(0.05)
        with LOCK:
            STATE["active"] -= 1
        t = tasks[0]
        return {t.name: {n: 1.0 / len(t.labels) for n in t.labels}}
"""


@pytest.fixture
def onnx_export(tmp_path):
    gliner.clear_shared_models()
    export = tmp_path / "export"
    export.mkdir()
    (export / "gliner_onnx.py").write_text(ONNX_RUNTIME, encoding="utf-8")
    (export / "model.onnx").write_bytes(b"")
    (export / "tokenizer.json").write_text("{}", encoding="utf-8")
    yield export
    gliner.clear_shared_models()
    for name in [n for n in sys.modules if n.startswith("petri_decide_gliner_onnx")]:
        del sys.modules[name]


def test_onnx_inference_runs_in_parallel(onnx_export):
    router = GlinerOnnxRouter(onnx_export)
    _in_threads(*(lambda: router.probabilities("barrier", LABELS, "") for _ in range(2)))


def test_onnx_serialize_option_keeps_one_inference_at_a_time(onnx_export):
    router = GlinerOnnxRouter(onnx_export, serialize=True)
    _in_threads(*(lambda: router.probabilities("slow", LABELS, "") for _ in range(4)))
    runtime_file = str((onnx_export / "gliner_onnx.py").resolve())
    (module,) = [
        m
        for n, m in list(sys.modules.items())
        if n.startswith("petri_decide_gliner_onnx") and getattr(m, "__file__", None) == runtime_file
    ]
    assert module.STATE["peak"] == 1
    assert router.describe()["serialize"] is True


# -- M5: failures are logged (never the content) and counted -------------------------------


def test_router_error_is_logged_without_the_text(caplog):
    def broken(text):
        raise RuntimeError("model file corrupted")

    cfg = base_config()
    orch = Orchestrator(cfg, router=FixedRouter(fn=broken), executors={"worker": lambda t: 1})
    with caplog.at_level(logging.WARNING, logger="petri_decide"):
        result = orch.run("calcul secret 0612345678", run_id="r-router")
    records = [r for r in caplog.records if "router" in r.getMessage()]
    assert records, [r.getMessage() for r in caplog.records]
    message = records[0].getMessage()
    assert "tri" in message and "RuntimeError" in message and "r-router" in message
    assert all("0612345678" not in r.getMessage() for r in caplog.records)
    assert result.final_state in ("done", "rejected")
    assert orch.stats["router_errors"] == 1


def test_execution_and_hook_failures_are_logged_and_counted(caplog):
    cfg = base_config()
    cfg["net"]["transitions"]["execute"]["hook"] = "notify"

    def failing(task):
        raise ValueError("boom")

    def hook(task):
        raise OSError("hook down")

    orch = Orchestrator(
        cfg, executors={"worker": failing}, hooks={"notify": hook}, human=lambda v: True
    )
    with caplog.at_level(logging.WARNING, logger="petri_decide"):
        orch.run("calcul", run_id="r-exec")
    messages = [r.getMessage() for r in caplog.records]
    assert any("execute" in m and "ValueError" in m and "r-exec" in m for m in messages)
    assert orch.stats["execution_failures"] == 1
    assert orch.stats["hook_failures"] == 0  # the hook is on the success transition

    orch_ok = Orchestrator(cfg, executors={"worker": lambda t: 1}, hooks={"notify": hook})
    with caplog.at_level(logging.WARNING, logger="petri_decide"):
        orch_ok.run("calcul", run_id="r-hook")
    assert any("notify" in r.getMessage() and "OSError" in r.getMessage() for r in caplog.records)
    assert orch_ok.stats["hook_failures"] == 1


def test_stats_is_a_read_only_snapshot():
    orch = Orchestrator(TEMPLATE)
    orch.run(SIMPLE)
    stats = orch.stats
    assert stats["runs"] == 1
    with pytest.raises(TypeError, match="does not support item assignment"):
        stats["runs"] = 5  # type: ignore[index]


# -- M6: batch failures and failing human policies are traced -------------------------------


def test_fatal_batch_failure_traces_every_execution_before_raising():
    sink = MemoryAuditSink()

    def boom(task):
        raise ValueError("panne")

    orch = Orchestrator(fan_config(), executors={"ea": lambda t: "A", "eb": boom}, audit=sink)
    with pytest.raises(RunError, match="run_b"):
        orch.run("x")
    kinds = [(e.kind, e.transition) for e in sink.events]
    assert ("execution_failed", "run_b") in kinds
    assert ("fired", "run_a") in kinds  # run_a really ran: its execution is traced


def test_failing_human_policy_is_traced_and_raises_run_error():
    sink = MemoryAuditSink()

    def broken(view):
        raise EOFError("stdin closed")

    orch = Orchestrator(TEMPLATE, human=broken, audit=sink)
    with pytest.raises(RunError, match="EOFError"):
        orch.run(COMPLEX)
    failed = [e for e in sink.events if e.kind == "execution_failed"]
    assert failed and failed[-1].error_type == "EOFError"


# -- m3: one shared pool; lifecycle -----------------------------------------------------------


def test_batch_pool_is_shared_and_closed():
    names: set[str] = set()

    def worker(task):
        names.add(threading.current_thread().name)
        return 1

    with Orchestrator(fan_config(), executors={"ea": worker, "eb": worker}, max_workers=2) as orch:
        for _ in range(5):
            orch.run("x")
    assert all(n.startswith("petri-batch") for n in names), names
    assert len(names) <= 2


def test_close_closes_the_sinks_and_is_idempotent():
    closed = []

    class Sink(MemoryAuditSink):
        def close(self):
            closed.append(True)

    orch = Orchestrator(TEMPLATE, audit=Sink())
    orch.run(SIMPLE)
    orch.close()
    orch.close()
    assert closed == [True]


# -- m4: JSONL sink kept open, fsync policy ------------------------------------------------------


@pytest.mark.skipif(not Path("/proc/self/fd").is_dir(), reason="needs /proc")
def test_jsonl_sink_keeps_its_file_open_until_close(tmp_path):
    path = tmp_path / "audit.jsonl"

    def open_on_path() -> int:
        count = 0
        for fd in Path("/proc/self/fd").iterdir():
            try:
                count += str(fd.readlink()) == str(path)
            except OSError:
                continue
        return count

    sink = JsonlAuditSink(path)
    Orchestrator(TEMPLATE, audit=sink).run(SIMPLE)
    assert open_on_path() == 1
    sink.close()
    assert open_on_path() == 0
    assert len(path.read_text(encoding="utf-8").splitlines()) >= 3


def test_jsonl_fsync_per_run_syncs_only_at_the_end_of_a_run(tmp_path, monkeypatch):
    synced: list[int] = []
    real = os.fsync
    monkeypatch.setattr(os, "fsync", lambda fd: (synced.append(fd), real(fd))[1])
    per_event = JsonlAuditSink(tmp_path / "a.jsonl")
    with per_event:
        Orchestrator(TEMPLATE, audit=per_event).run(SIMPLE)
    every = len(synced)
    synced.clear()
    per_run = JsonlAuditSink(tmp_path / "b.jsonl", fsync="per_run")
    with per_run:
        Orchestrator(TEMPLATE, audit=per_run).run(SIMPLE)
    assert 1 <= len(synced) < every
    with pytest.raises(ValueError, match="fsync"):
        JsonlAuditSink(tmp_path / "c.jsonl", fsync="sometimes")


def test_jsonl_sink_follows_a_rotated_file(tmp_path):
    path = tmp_path / "audit.jsonl"
    with JsonlAuditSink(path) as sink:
        orch = Orchestrator(TEMPLATE, audit=sink)
        orch.run(SIMPLE)
        path.rename(tmp_path / "audit.jsonl.1")
        orch.run(SIMPLE)
    lines = path.read_text(encoding="utf-8").splitlines()
    assert json.loads(lines[0])["kind"] == "run_started"


# -- m5: retention in the background -----------------------------------------------------------


def test_retention_purge_does_not_block_the_request():
    release = threading.Event()

    class SlowStore(MemoryCheckpointStore):
        def purge(self, older_than=0, *, finished_only=True):
            release.wait(3)
            return super().purge(older_than, finished_only=finished_only)

    orch = Orchestrator(TEMPLATE, checkpoints=SlowStore(), retention="1d")
    started = time.perf_counter()
    orch.run(SIMPLE)
    elapsed = time.perf_counter() - started
    release.set()
    orch.close()
    assert elapsed < 1.5


def test_public_purge_is_synchronous():
    store = MemoryCheckpointStore()
    orch = Orchestrator(TEMPLATE, checkpoints=store, retention="0")
    orch.run(SIMPLE, run_id="old")
    orch.close()
    assert orch.purge() == [] or store.load("old") is None
    assert store.load("old") is None


# -- m9: public implicit reviewers ---------------------------------------------------------------


def test_implicit_reviewers_is_public_and_the_cli_uses_it():
    orch = Orchestrator(TEMPLATE)
    assert isinstance(orch.implicit_reviewers, frozenset)
    tree = ast.parse((ROOT / "src" / "petri_decide" / "cli.py").read_text(encoding="utf-8"))
    private = [
        n.attr
        for n in ast.walk(tree)
        if isinstance(n, ast.Attribute) and n.attr == "_implicit_reviewers"
    ]
    assert private == []


# -- S7: small performance points -------------------------------------------------------------


def test_run_many_does_not_materialize_its_inputs():
    pulled = [0]
    done = [0]
    lag: list[int] = []
    lock = threading.Lock()

    def items():
        for i in range(40):
            with lock:
                lag.append(pulled[0] - done[0])
                pulled[0] += 1
            yield f"texte {i}"

    def finish(_):  # every input ends with the review (fallback of base_config)
        with lock:
            done[0] += 1
        return True

    orch = Orchestrator(base_config(), executors={"worker": lambda t: 1}, human=finish)
    results = orch.run_many(items(), concurrency=2)
    assert len(results) == 40
    assert max(lag) <= 8, max(lag)


def test_shared_examples_is_linear():
    calibration = [LabeledSample(f"texte {i}", "a") for i in range(40_000)]
    evaluation = [LabeledSample(f"TEXTE {i}", "a") for i in range(40_000)]
    started = time.perf_counter()
    shared = shared_examples(calibration, evaluation)
    assert len(shared) == 40_000
    assert time.perf_counter() - started < 1.0


def test_keyed_gate_does_not_hash_the_content_twice(monkeypatch):
    from petri_decide.routing import gate as gate_module

    def forbidden(text):
        raise AssertionError("sha256 of the content computed then discarded")

    monkeypatch.setattr(gate_module, "sha256_text", forbidden, raising=False)
    sink = MemoryAuditSink()
    Orchestrator(TEMPLATE, audit=sink, audit_key=KEY).run(SIMPLE)
    decisions = [e for e in sink.events if e.kind == "decision"]
    assert decisions and decisions[0].reason != "router_error"
    assert decisions[0].content_hash.startswith("hmac-sha256:")
