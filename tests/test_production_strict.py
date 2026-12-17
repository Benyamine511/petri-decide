"""``production-strict`` profile (ADR 0006): refusal at startup, exceptions, doctor, CLI.

Synthetic data only; the audit key below is a test constant, never a real secret.
"""

from __future__ import annotations

import copy
import json
import warnings
from pathlib import Path
from typing import Any

import pytest
import yaml

import petri_decide
from petri_decide import (
    FileEffectStore,
    FileReceiptStore,
    Idempotent,
    MemoryEffectStore,
    Orchestrator,
    StrictProfileError,
)
from petri_decide.audit.chain import verify_audit
from petri_decide.audit.sinks import JsonlAuditSink, MemoryAuditSink
from petri_decide.cli import main
from petri_decide.config.loader import load_config
from petri_decide.config.profile import STRICT_CHECKS, parse_profile
from petri_decide.doctor import diagnose
from petri_decide.errors import ConfigError
from petri_decide.persistence import FileRunCoordinator
from petri_decide.persistence.store import FileCheckpointStore, MemoryCheckpointStore
from petri_decide.profiles import STRICT_MAX_WORKERS, pinned_model

KEY = "synthetic-test-only-strict-key-7d1e4b9a2c6f8e0a3b5d7c9e1f2a4b6c"
PINNED = "gpt-4o-2024-08-06"


class FakeLLM:
    """Executor declared as sending to a model, fully bounded by default."""

    sends_to_llm = True

    def __init__(
        self, *, timeout: float | None = 30, max_tokens: int | None = 256, model: Any = PINNED
    ):
        self.timeout = timeout
        self.max_tokens = max_tokens
        self.model = model

    def __call__(self, task: Any) -> str:
        return "synthetic answer"


def _raw() -> dict[str, Any]:
    raw = yaml.safe_load(Path(petri_decide.example_config()).read_text(encoding="utf-8"))
    raw["humans"] = {"default": {"type": "reject_if_matches", "pattern": "synthetic-forbidden"}}
    raw["profile"] = "production-strict"
    return raw


def _options(tmp_path: Path, **changes: Any) -> dict[str, Any]:
    options: dict[str, Any] = {
        "executors": {"llm": FakeLLM()},
        "audit": [JsonlAuditSink(tmp_path / "audit.jsonl")],
        "checkpoints": FileCheckpointStore(tmp_path / "checkpoints"),
        "coordinator": FileRunCoordinator(tmp_path / "leases"),
        "audit_key": KEY,
        "audit_key_env": None,
    }
    options.update(changes)
    return options


def _refused(raw: dict[str, Any], options: dict[str, Any]) -> StrictProfileError:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with pytest.raises(StrictProfileError, match="production-strict profile") as caught:
            Orchestrator(raw, **options)
    return caught.value


def _codes(error: StrictProfileError) -> list[str]:
    return [finding.code for finding in error.findings]


def test_compliant_strict_workflow_starts_runs_and_records_its_profile(tmp_path):
    with Orchestrator(_raw(), **_options(tmp_path)) as orch:
        assert orch.profile.strict
        assert orch.provenance["profile"] == "production-strict"
        assert orch.provenance["strict_exceptions"] == {}
        result = orch.run("Compare les offres A et B et recommande la meilleure.")
    assert result.final_state == "deployed"
    started = json.loads((tmp_path / "audit.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert started["kind"] == "run_started"
    assert started["extra"]["profile"] == {"name": "production-strict", "exceptions": {}}
    assert verify_audit(tmp_path / "audit.jsonl", key=KEY).ok


def test_default_profile_is_unchanged(tmp_path):
    raw = _raw()
    del raw["profile"]
    sink = MemoryAuditSink()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        orch = Orchestrator(raw, audit=[sink], audit_key_env=None, max_workers=1000)
    assert not orch.profile.strict
    assert "profile" not in orch.provenance and "strict_exceptions" not in orch.provenance
    orch.run("Résume ce paragraphe en deux phrases.")
    assert "profile" not in sink.events[0].extra
    assert orch.run_many(["Résume ce texte."], concurrency=500)[0].ok


def _router_with(**attributes: Any) -> Any:
    class SyntheticRouter:
        def probabilities(self, text: str, labels: Any, instruction: str) -> dict[str, float]:
            return {label.name: 1.0 / len(labels) for label in labels}

    router = SyntheticRouter()
    for name, value in attributes.items():
        setattr(router, name, value)
    return router


class NoFreshnessStore:
    """Durable store without freshness records (custom store of a 0.8.1 application)."""

    def __init__(self, directory: Path) -> None:
        self._inner = FileCheckpointStore(directory)

    def save(self, run_id: str, state: dict[str, Any]) -> None:
        self._inner.save(run_id, state)

    def load(self, run_id: str) -> dict[str, Any] | None:
        return self._inner.load(run_id)

    def delete(self, run_id: str) -> None:
        self._inner.delete(run_id)

    def list_runs(self) -> list[str]:
        return self._inner.list_runs()


def _no_output_guard(raw: dict[str, Any], options: dict[str, Any], tmp: Path) -> None:
    del raw["output_guard"]


def _allow_policy(raw: dict[str, Any], options: dict[str, Any], tmp: Path) -> None:
    raw["output_guard"]["policy"] = "allow"


def _allow_on_transition(raw: dict[str, Any], options: dict[str, Any], tmp: Path) -> None:
    raw["net"]["transitions"]["run_llm"]["output_policy"] = "allow"


CASES: dict[str, tuple[Any, str, str]] = {
    "no_audit": (lambda r, o, t: o.update(audit=[]), "no_audit", "JsonlAuditSink"),
    "unsigned_audit": (
        lambda r, o, t: o.update(audit_key=None),
        "unsigned_audit",
        "PETRI_AUDIT_KEY",
    ),
    "approve_all": (
        lambda r, o, t: r.update(humans={"default": {"type": "approve_all", "trial_only": True}}),
        "approve_all_reviewer",
        "configure humans",
    ),
    "no_output_guard": (_no_output_guard, "no_output_guard", "output_guard: {policy: block}"),
    "allow_policy": (_allow_policy, "no_output_guard", "allowed by policy allow"),
    "allow_on_transition": (_allow_on_transition, "no_output_guard", "'run_llm'"),
    "timeout": (
        lambda r, o, t: o.update(executors={"llm": FakeLLM(timeout=None)}),
        "executor_without_timeout",
        "set timeout",
    ),
    "max_tokens": (
        lambda r, o, t: o.update(executors={"llm": FakeLLM(max_tokens=None)}),
        "unbounded_response",
        "set max_tokens",
    ),
    "unpinned": (
        lambda r, o, t: o.update(executors={"llm": FakeLLM(model="gpt-4o")}),
        "unpinned_model",
        "dated snapshot",
    ),
    "model_object": (
        lambda r, o, t: o.update(executors={"llm": FakeLLM(model=object())}),
        "unpinned_model",
        "a model object",
    ),
    "supply_chain": (
        lambda r, o, t: o.update(
            router=_router_with(supply_chain_warning="model m at revision 'main' can move")
        ),
        "unverified_supply_chain",
        "revision 'main'",
    ),
    "memory_audit": (
        lambda r, o, t: o.update(audit=[MemoryAuditSink()]),
        "memory_storage",
        "MemoryAuditSink",
    ),
    "memory_checkpoints": (
        lambda r, o, t: o.update(checkpoints=MemoryCheckpointStore()),
        "memory_storage",
        "FileCheckpointStore",
    ),
    "no_checkpoints": (
        lambda r, o, t: o.update(checkpoints=None),
        "no_durable_checkpoints",
        "--checkpoints DIR",
    ),
    "no_freshness": (
        lambda r, o, t: o.update(checkpoints=NoFreshnessStore(t / "custom")),
        "checkpoint_store_without_freshness",
        "save_freshness",
    ),
    "uncalibrated": (
        lambda r, o, t: o.update(router=_router_with()),
        "uncalibrated_routing",
        "calibrate --conformal",
    ),
    "egress_exempt": (
        lambda r, o, t: o.update(egress_exempt=["llm"]),
        "pii_destination_without_policy",
        "egress guard",
    ),
    "max_workers": (
        lambda r, o, t: o.update(max_workers=STRICT_MAX_WORKERS + 1),
        "unbounded_concurrency",
        f"ceiling of the profile ({STRICT_MAX_WORKERS})",
    ),
    "max_calls": (
        lambda r, o, t: r["net"].pop("max_calls"),
        "no_call_budget",
        "net.max_calls",
    ),
    "unverified": (
        lambda r, o, t: o.update(require_verified=False),
        "unverified_net",
        "require_verified=True",
    ),
    "audit_without_history": (
        lambda r, o, t: o["audit"].append(ForwardingSink()),
        "audit_without_history",
        "run history",
    ),
    "checkpoints_without_coordinator": (
        lambda r, o, t: o.pop("coordinator"),
        "checkpoints_without_coordinator",
        "coordinator=FileRunCoordinator",
    ),
    "effect_on_receipt_store": (
        lambda r, o, t: o["executors"].update(
            llm=Idempotent(FakeLLM(), FileReceiptStore(t / "receipts"))
        ),
        "effect_without_lifecycle",
        "FileEffectStore",
    ),
    "effect_in_memory": (
        lambda r, o, t: o["executors"].update(llm=Idempotent(FakeLLM(), MemoryEffectStore())),
        "effect_without_lifecycle",
        "in memory",
    ),
    "effect_retried_blindly": (
        lambda r, o, t: o["executors"].update(
            llm=Idempotent(FakeLLM(), FileEffectStore(t / "effects"), on_unknown="retry")
        ),
        "effect_without_lifecycle",
        "on_unknown",
    ),
}


@pytest.mark.parametrize("case", sorted(CASES))
def test_each_disabled_protection_is_refused_with_an_actionable_message(tmp_path, case):
    change, code, hint = CASES[case]
    raw, options = _raw(), _options(tmp_path)
    change(raw, options, tmp_path)
    error = _refused(raw, options)
    assert code in _codes(error)
    finding = next(f for f in error.findings if f.code == code)
    assert hint in finding.message
    assert f"[{code}]" in str(error) and "strict_exceptions" in str(error)
    assert isinstance(error, ConfigError)


def test_every_check_is_exercised_and_documented():
    exercised = {code for _, code, _ in CASES.values()}
    assert exercised == set(STRICT_CHECKS)
    docs = (Path(__file__).parents[1] / "docs" / "production.md").read_text(encoding="utf-8")
    assert all(f"`{code}`" in docs for code in STRICT_CHECKS)


class SettingsLLM(FakeLLM):
    """Executor declaring its limits like PydanticAIExecutor (model_settings)."""

    def __init__(self, settings: dict[str, Any] | None) -> None:
        super().__init__(max_tokens=None)
        self.model_settings = settings
        del self.model
        self.model_name = "openai:" + PINNED


def test_max_tokens_declared_in_model_settings_is_accepted(tmp_path):
    options = _options(tmp_path, executors={"llm": SettingsLLM({"max_tokens": 128})})
    Orchestrator(_raw(), **options).close()
    options = _options(tmp_path, executors={"llm": SettingsLLM({"temperature": 0})})
    assert _codes(_refused(_raw(), options)) == ["unbounded_response"]


def test_all_failing_checks_are_reported_at_once(tmp_path):
    raw = _raw()
    del raw["output_guard"]
    error = _refused(raw, {"executors": {"llm": FakeLLM(timeout=None)}, "audit_key_env": None})
    assert {"unsigned_audit", "no_audit", "no_durable_checkpoints", "no_output_guard"} <= set(
        _codes(error)
    )
    assert "executor_without_timeout" in _codes(error)


def test_a_justified_exception_relaxes_one_check_and_is_recorded(tmp_path):
    raw = _raw()
    raw["strict_exceptions"] = {
        "unpinned_model": "synthetic gateway pins the model version on the server side",
        "no_call_budget": "unused here: recorded only when the check fails",
    }
    options = _options(tmp_path, executors={"llm": FakeLLM(model="gpt-4o")})
    with Orchestrator(raw, **options) as orch:
        assert orch.provenance["strict_exceptions"] == {
            "unpinned_model": "synthetic gateway pins the model version on the server side"
        }
        orch.run("Compare les offres A et B et recommande la meilleure.")
    started = json.loads((tmp_path / "audit.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert started["extra"]["profile"]["exceptions"] == {
        "unpinned_model": "synthetic gateway pins the model version on the server side"
    }
    # The exception covers only its check.
    options = _options(tmp_path, executors={"llm": FakeLLM(model="gpt-4o", timeout=None)})
    assert _codes(_refused(raw, options)) == ["executor_without_timeout"]


def test_python_arguments_take_precedence_over_the_configuration(tmp_path):
    raw = _raw()
    raw["strict_exceptions"] = {"no_audit": "synthetic: audit written by the caller"}
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        relaxed = Orchestrator(raw, profile="default", audit_key_env=None)
    assert not relaxed.profile.strict
    del raw["profile"], raw["strict_exceptions"]
    options = _options(tmp_path, audit=[])
    error = _refused(raw, {**options, "profile": "production-strict"})
    assert _codes(error) == ["no_audit"]
    exceptions = {"no_audit": "synthetic: audit written by the caller"}
    orch = Orchestrator(raw, **options, profile="production-strict", strict_exceptions=exceptions)
    assert orch.provenance["strict_exceptions"] == exceptions


def test_run_many_concurrency_is_bounded_under_the_profile(tmp_path):
    with Orchestrator(_raw(), **_options(tmp_path)) as orch:
        assert orch.run_many(["Résume ce texte."], concurrency=STRICT_MAX_WORKERS)[0].ok
        with pytest.raises(StrictProfileError, match=r"concurrency=65 exceeds"):
            orch.run_many(["Résume ce texte."], concurrency=STRICT_MAX_WORKERS + 1)


@pytest.mark.parametrize(
    ("profile", "exceptions", "message"),
    [
        ("production", None, "unknown profile 'production'"),
        ("production-strict", {"no_such_check": "justification text"}, "unknown check"),
        ("production-strict", {"no_audit": "short"}, "at least 10 characters"),
        ("production-strict", {"no_audit": 42}, "at least 10 characters"),
        ("production-strict", ["no_audit"], "object {check: justification} expected"),
        ("default", {"no_audit": "justification text"}, "only meaningful with profile"),
        (None, {"no_audit": "justification text"}, "only meaningful with profile"),
    ],
)
def test_invalid_profile_settings_are_refused_at_load_time(profile, exceptions, message):
    raw = _raw()
    raw.pop("profile")
    if profile is not None:
        raw["profile"] = profile
    raw["strict_exceptions"] = exceptions
    with pytest.raises(ConfigError, match=message):
        load_config(raw)


def test_parse_profile_defaults():
    assert parse_profile(None, None) == ("default", {})
    assert parse_profile("default", {}) == ("default", {})


@pytest.mark.parametrize(
    ("name", "pinned"),
    [
        ("gpt-4o-2024-08-06", True),
        ("openai:gpt-4o-2024-08-06", True),
        ("claude-3-5-sonnet-20241022", True),
        ("gemini-1.5-pro-002", True),
        ("gpt-4-0613", True),
        ("llama3@sha256:" + "a" * 64, True),
        ("gpt-4o", False),
        ("qwen2.5:7b", False),
        ("mistral-large-latest", False),
    ],
)
def test_pinned_model_names(name, pinned):
    assert pinned_model(name) is pinned


def _write(tmp_path: Path, raw: dict[str, Any]) -> Path:
    path = tmp_path / "workflow.yaml"
    path.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
    return path


def test_doctor_reports_the_workflow_checks_of_the_profile(tmp_path, monkeypatch):
    monkeypatch.delenv("PETRI_AUDIT_KEY", raising=False)
    raw = _raw()
    raw["strict_exceptions"] = {"no_call_budget": "synthetic: budget enforced upstream"}
    del raw["net"]["max_calls"]
    raw["humans"] = {"default": {"type": "approve_all", "trial_only": True}}
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        report = diagnose(_write(tmp_path, raw))
    profile = [c for c in report.checks if c.name == "profile"]
    statuses = {c.message.split("]")[0].lstrip("["): c.status for c in profile if "]" in c.message}
    assert statuses["unsigned_audit"] == "error"
    assert statuses["approve_all_reviewer"] == "error"
    assert not report.ok
    assert all(c.status != "error" or "no_call_budget" not in c.message for c in profile)
    assert any(c.status == "info" and "--checkpoints DIR" in c.message for c in profile)


def test_doctor_profile_option_and_clean_workflow(tmp_path, monkeypatch):
    monkeypatch.setenv("PETRI_AUDIT_KEY", KEY)
    raw = _raw()
    del raw["profile"]
    path = _write(tmp_path, raw)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        assert not [c for c in diagnose(path).checks if c.name == "profile"]
        checks = [
            c for c in diagnose(path, profile="production-strict").checks if c.name == "profile"
        ]
    assert [c.status for c in checks] == ["ok", "info"]
    bad = copy.deepcopy(raw)
    bad["profile"] = "production-strict"
    bad["strict_exceptions"] = {"no_audit": "synthetic justification"}
    path = _write(tmp_path, bad)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        checks = [c for c in diagnose(path, profile="default").checks if c.name == "orchestrator"]
    assert not checks or all(c.status != "error" for c in checks)


def test_cli_run_refuses_and_tools_still_work_on_a_strict_workflow(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("PETRI_AUDIT_KEY", KEY)
    path = _write(tmp_path, _raw())
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        code = main(["run", str(path), "Résume ce texte."])
        assert code != 0
        assert "production-strict profile" in capsys.readouterr().err
        assert main(["verify", str(path), "--no-smoke"]) == 0
        assert main(["doctor", str(path), "--profile", "production-strict", "--json"]) in (0, 1)


def _idempotent(executor: Any, tmp_path: Path) -> Any:
    # An effect store: production-strict refuses a receipt store (effect_without_lifecycle).
    return Idempotent(executor, FileEffectStore(tmp_path / "effects"))


def test_a_compliant_llm_executor_wrapped_in_idempotent_is_accepted(tmp_path):
    wrapped = _idempotent(FakeLLM(), tmp_path)
    with Orchestrator(_raw(), **_options(tmp_path, executors={"llm": wrapped})) as orch:
        assert orch.profile.strict
        assert orch.run("Compare les offres A et B et recommande la meilleure.").ok


def test_a_non_compliant_llm_executor_wrapped_in_idempotent_is_refused(tmp_path):
    wrapped = _idempotent(FakeLLM(timeout=None, max_tokens=None, model="gpt-4o"), tmp_path)
    error = _refused(_raw(), _options(tmp_path, executors={"llm": wrapped}))
    assert sorted(_codes(error)) == [
        "executor_without_timeout",
        "unbounded_response",
        "unpinned_model",
    ]


def test_doctor_reports_a_failing_proof_as_unverified_net(tmp_path, monkeypatch):
    monkeypatch.setenv("PETRI_AUDIT_KEY", KEY)
    raw = _raw()
    raw["net"]["max_fires"] = 1  # the proof shows that the guard can be reached
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        report = diagnose(_write(tmp_path, raw))
    profile = [c for c in report.checks if c.name == "profile"]
    assert any(c.status == "error" and "[unverified_net]" in c.message for c in profile)
    assert not any(c.status == "ok" for c in profile)


class ForwardingSink:
    """Audit sink that forwards events elsewhere and cannot read them back."""

    def emit(self, event: Any) -> None:
        pass


def test_a_db_api_audit_sink_satisfies_the_strict_profile(tmp_path):
    import sqlite3

    from petri_decide.audit.sinks import DbApiAuditSink

    sink = DbApiAuditSink(lambda: sqlite3.connect(tmp_path / "audit.db"))
    with sink:
        orch = Orchestrator(_raw(), **_options(tmp_path, audit=[sink]))
        assert orch.run("Synthetic request to compare offers A and B.").ok


def test_an_effect_store_without_reconciler_is_accepted(tmp_path):
    # Unknown outcomes go to the human review queue of the effect store (ADR 0004).
    effect = Idempotent(FakeLLM(), FileEffectStore(tmp_path / "effects"))
    options = _options(tmp_path, executors={"llm": effect})
    with Orchestrator(_raw(), **options) as orch:
        assert orch.profile.strict
