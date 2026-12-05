"""Second round of 0.6.0 (RevueCode RC-N7): edge cases of the new code, and a few old
branches that had no test, so the coverage keeps a real margin above the CI threshold.
"""

from __future__ import annotations

import json
import secrets
import sys
import warnings
from pathlib import Path

import pytest

from helpers import TEMPLATE, load_yaml
from petri_decide import (
    CheckpointError,
    ConfigError,
    JsonlAuditSink,
    MemoryCheckpointStore,
    Orchestrator,
    Secret,
    verify_audit,
)
from petri_decide.audit import AuditHasher
from petri_decide.audit._key_strength import estimated_key_bits
from petri_decide.audit.chain import resolve_audit_key
from petri_decide.audit.hashing import canonical_payload
from petri_decide.audit.sinks import HEAD_FORMAT
from petri_decide.execution.egress import EgressGuard
from petri_decide.execution.feedback import summarize_error
from petri_decide.routing import ConformalCalibration, gliner
from petri_decide.routing.conformal import fit_conformal

COMPLEX = "Compare les offres A et B et recommande la meilleure."
KEY = secrets.token_urlsafe(32)


def ok_llm(task):
    task.charge(1)
    return "ok"


def _runs(path: Path, count: int = 2, prefix: str = "r") -> list[str]:
    with JsonlAuditSink(path, fsync=False) as sink:
        orch = Orchestrator(TEMPLATE, executors={"llm": ok_llm}, audit=sink, audit_key=KEY)
        for i in range(1, count + 1):
            orch.run(COMPLEX, run_id=f"{prefix}{i}")
    return path.read_text(encoding="utf-8").splitlines()


# -- audit head ---------------------------------------------------------------------------


def test_head_unreadable_or_unknown_is_an_error(tmp_path):
    path = tmp_path / "a.jsonl"
    _runs(path)
    head = tmp_path / "a.jsonl.head"
    head.write_text("{not json", encoding="utf-8")
    report = verify_audit(path, key=KEY)
    assert not report.ok and any("unreadable" in e for e in report.errors)
    head.write_text(json.dumps({"format": "other", "instances": {}}), encoding="utf-8")
    report = verify_audit(path, key=KEY)
    assert not report.ok and any("unknown format" in e for e in report.errors)


def test_head_with_an_invalid_entry_is_an_error(tmp_path):
    path = tmp_path / "a.jsonl"
    _runs(path)
    bad = {"format": HEAD_FORMAT, "instances": {"x": {"instance_seq": True}}}
    report = verify_audit(path, key=KEY, head=bad)
    assert not report.ok and any("invalid entry" in e for e in report.errors)


def test_head_ahead_by_many_runs_is_summarized(tmp_path):
    path = tmp_path / "a.jsonl"
    _runs(path)
    with JsonlAuditSink(path, fsync=False) as sink:
        head = sink.head
    (instance,) = head["instances"]
    head["instances"][instance] = {**head["instances"][instance], "instance_seq": 30}
    report = verify_audit(path, key=KEY, head=head)
    assert any("3 to 30" in e for e in report.errors), report.errors


def test_head_behind_the_file_only_warns(tmp_path):
    path = tmp_path / "a.jsonl"
    lines = _runs(path, count=3)
    started = [json.loads(x) for x in lines if json.loads(x)["kind"] == "run_started"]
    instance = started[0]["extra"]["instance"]
    head = {
        "format": HEAD_FORMAT,
        "instances": {instance: {"instance_seq": 2, "run_id": "r2", "hash": started[1]["hash"]}},
    }
    report = verify_audit(path, key=KEY, head=head)
    assert report.ok, report.errors
    assert any("not in the audit head" in w for w in report.warnings)


def test_sink_reopened_continues_its_head_and_ignores_a_corrupt_one(tmp_path):
    path = tmp_path / "a.jsonl"
    _runs(path, count=1, prefix="a")
    _runs(path, count=1, prefix="b")  # second orchestrator, same file
    with JsonlAuditSink(path) as sink:
        assert len(sink.head["instances"]) == 2
    assert verify_audit(path, key=KEY).ok
    (tmp_path / "a.jsonl.head").write_text("garbage", encoding="utf-8")
    with JsonlAuditSink(path) as sink:
        assert sink.head["instances"] == {}


def test_rotated_file_starts_a_new_head(tmp_path):
    path = tmp_path / "a.jsonl"
    sink = JsonlAuditSink(path, fsync=False)
    orch = Orchestrator(TEMPLATE, executors={"llm": ok_llm}, audit=sink, audit_key=KEY)
    orch.run(COMPLEX, run_id="r1")
    path.rename(tmp_path / "a.jsonl.1")
    orch.run(COMPLEX, run_id="r2")
    sink.close()
    (entry,) = json.loads((tmp_path / "a.jsonl.head").read_text())["instances"].values()
    assert entry["run_id"] == "r2"
    # The new file starts at run 2: allowed as incomplete (rotation), head consistent.
    report = verify_audit(path, key=KEY, allow_incomplete=True)
    assert report.ok, report.errors


def test_invalid_instance_in_a_run_started_is_reported():
    hasher = AuditHasher(Secret(KEY))
    data = {
        "run_id": "r",
        "seq": 1,
        "ts": 0.0,
        "kind": "run_started",
        "input_hash": "x",
        "config_hash": "c",
        "extra": {"instance": "i", "instance_seq": "1"},
        "key_id": hasher.key_id,
    }
    data["hash"] = hasher.event_hash(data)
    report = verify_audit([data], key=KEY, allow_incomplete=True)
    assert any("invalid instance" in e for e in report.errors)


# -- executors and guard ------------------------------------------------------------------


def test_python_executor_inherits_sends_to_llm_from_its_function(tmp_path, monkeypatch):
    module = tmp_path / "local_steps.py"
    module.write_text(
        "def lookup(task):\n    return 'ok'\nlookup.sends_to_llm = False\n", encoding="utf-8"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    raw = load_yaml(TEMPLATE)
    raw["executors"]["llm"] = {"type": "python", "callable": "local_steps:lookup"}
    orch = Orchestrator(raw, audit_key_env=None)
    assert orch.executors["llm"].sends_to_llm is False
    assert any("sends_to_llm = False" in w for w in orch.verify(smoke=False).warnings)
    sys.modules.pop("local_steps", None)


def test_yaml_egress_guard_must_be_a_boolean():
    raw = load_yaml(TEMPLATE)
    raw["executors"]["llm"] = {"type": "python", "callable": "x:y", "egress_guard": "no"}
    with pytest.raises(ConfigError, match="egress_guard"):
        Orchestrator(raw, audit_key_env=None)


def test_unknown_egress_exemption_is_refused():
    with pytest.raises(ConfigError, match="egress_exempt"):
        Orchestrator(TEMPLATE, egress_exempt=["nobody"], audit_key_env=None)


def test_empty_guard_is_falsy():
    assert not EgressGuard({})
    assert EgressGuard({"pii": lambda t: True})


# -- keys, hashing, checkpoints -----------------------------------------------------------


def test_key_estimate_of_an_empty_value_is_zero():
    assert estimated_key_bits("") == 0.0


def test_resolve_audit_key_accepts_a_secret():
    assert resolve_audit_key(Secret(KEY), None) is not None


def test_canonical_payload_refuses_an_unhashable_key():
    with pytest.raises(TypeError, match="canonicalized"):
        canonical_payload({object(): 1})


def test_resume_without_key_of_a_run_started_with_a_key_is_refused():
    class Crash(BaseException):
        pass

    def crashing(task):
        raise Crash()

    store = MemoryCheckpointStore()
    with pytest.raises(Crash):
        Orchestrator(TEMPLATE, executors={"llm": crashing}, checkpoints=store, audit_key=KEY).run(
            COMPLEX, run_id="v"
        )
    orch = Orchestrator(TEMPLATE, checkpoints=store, audit_key_env=None)
    with pytest.raises(CheckpointError, match="started with an audit key"):
        orch.resume("v")


# -- calibration --------------------------------------------------------------------------


def test_calibration_content_checks():
    with pytest.raises(ValueError, match="probability"):
        fit_conformal([({"a": "x"}, "a")], ("a", "b"), context="sha256:" + "0" * 64)
    with pytest.raises(ValueError, match="non-negative"):
        ConformalCalibration(
            alpha=0.1, mode="global", labels=("a",), qhat={"*": 0.5}, counts={"a": -1}
        )
    base = {"format": "petri-decide/conformal@2", "mode": "global", "labels": ["a"]}
    with pytest.raises(ValueError, match="counts"):
        ConformalCalibration.from_dict({**base, "qhat": {}, "counts": []})
    with pytest.raises(ValueError, match="context"):
        ConformalCalibration.from_dict({**base, "qhat": {}, "context": 3})
    with pytest.raises(ValueError, match="invalid content"):
        ConformalCalibration.from_dict({**base, "qhat": {}, "context": "sha256:x"})


def test_onnx_options_are_checked(tmp_path):
    with pytest.raises(ConfigError, match="serialize"):
        gliner.GlinerOnnxRouter(tmp_path, serialize="yes")
    with pytest.raises(ConfigError, match="mapping"):
        gliner.GlinerOnnxRouter(tmp_path, sha256=["x"])


# -- feedback -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("detail", "expected"),
    [
        ("run_llm: ExecutionError: unreachable server (timed out)", "deadline"),
        ("run_llm: ExecutionError: unreachable server (refused)", "unreachable"),
        ("run_llm: APIError: boom", "server error"),
        ("run_llm: ExecutionError: total deadline exceeded after 60 s", "deadline"),
    ],
)
def test_error_summary_of_server_failures(detail, expected):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        assert expected in summarize_error(detail)


def test_on_windows_the_audit_file_is_closed_between_events(tmp_path, monkeypatch):
    """Windows refuses to move an open file: log rotation needs it closed (0.6.1).

    Red on 0.6.0 (CI windows-latest): ``rename`` raised ``PermissionError`` (WinError 32)
    while the sink held the file, so the documented log rotation did not work there.
    """
    from petri_decide.audit import sinks

    monkeypatch.setattr(sinks, "_KEEP_FILE_OPEN", False, raising=False)
    path = tmp_path / "a.jsonl"
    sink = JsonlAuditSink(path, fsync=False)
    orch = Orchestrator(TEMPLATE, executors={"llm": ok_llm}, audit=sink, audit_key=KEY)
    orch.run(COMPLEX, run_id="r1")
    assert sink._handle is None  # nothing held between events
    path.rename(tmp_path / "a.jsonl.1")
    orch.run(COMPLEX, run_id="r2")
    sink.close()
    assert verify_audit(path, key=KEY, allow_incomplete=True).ok
    assert verify_audit(tmp_path / "a.jsonl.1", key=KEY, allow_incomplete=True).ok
