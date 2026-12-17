"""``petri-decide effects``: list, show, resolve and summarize effects (ADR 0004).

Synthetic data only.
"""

from __future__ import annotations

import io
import json

import pytest

from petri_decide import EffectState, FileEffectStore, FileRunCoordinator
from petri_decide.cli import main
from petri_decide.effects import advance

S = EffectState


def _escalate(store, key, at=10.0):
    record = advance(None, S.IN_FLIGHT, key=key, run_id=key.split(":")[0], transition="pay", now=at)
    store.put(record)
    for state in (S.UNKNOWN, S.ESCALATED):
        record = advance(record, state, now=at, error="TimeoutError")
        store.put(record)


def _cli(*argv):
    out, err = io.StringIO(), io.StringIO()
    code = main(["effects", *argv], out=out, err=err)
    return code, out.getvalue(), err.getvalue()


@pytest.fixture
def folder(tmp_path):
    store = FileEffectStore(tmp_path / "effects")
    _escalate(store, "r1:pay:0")
    store.put(advance(None, S.IN_FLIGHT, key="r2:pay:0", run_id="r2", transition="pay", now=20.0))
    return tmp_path / "effects"


def test_list_shows_the_effects_awaiting_review(folder):
    code, out, _ = _cli("list", str(folder))
    assert code == 0
    assert "r1:pay:0" in out
    assert "escalated" in out
    assert "r2:pay:0" not in out
    code, out, _ = _cli("list", str(folder), "--all", "--json")
    rows = json.loads(out)
    assert sorted((r["key"], r["state"]) for r in rows) == [
        ("r1:pay:0", "escalated"),
        ("r2:pay:0", "in_flight"),
    ]
    assert rows[0]["error"] in ("TimeoutError", None)


def test_show_prints_the_record_and_its_history(folder):
    code, out, _ = _cli("show", str(folder), "r1:pay:0")
    assert code == 0
    record = json.loads(out)
    assert [h["state"] for h in record["history"]] == ["in_flight", "unknown", "escalated"]


def test_resolve_records_the_decision(folder):
    code, out, _ = _cli(
        "resolve",
        str(folder),
        "r1:pay:0",
        "--as",
        "succeeded",
        "--value",
        '{"charged": 10}',
        "--by",
        "ops-1",
        "--note",
        "seen in the provider console",
    )
    assert code == 0
    assert "succeeded" in out
    record = FileEffectStore(folder).get("r1:pay:0")
    assert (record.state, record.value, record.resolution["by"]) == (
        S.SUCCEEDED,
        {"charged": 10},
        "ops-1",
    )


def test_resolve_under_the_run_lease(folder, tmp_path):
    leases = tmp_path / "leases"
    held = FileRunCoordinator(leases).acquire("r1", 60.0)
    code, _, err = _cli(
        "resolve",
        str(folder),
        "r1:pay:0",
        "--as",
        "failed",
        "--by",
        "ops-1",
        "--leases",
        str(leases),
    )
    assert code == 2
    assert "already running" in err
    FileRunCoordinator(leases).release(held)
    code, _, _ = _cli(
        "resolve",
        str(folder),
        "r1:pay:0",
        "--as",
        "failed",
        "--by",
        "ops-1",
        "--leases",
        str(leases),
    )
    assert code == 0
    assert FileEffectStore(folder).get("r1:pay:0").token == held.token + 1


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (("resolve", "{f}", "r2:pay:0", "--as", "failed", "--by", "ops-1"), "not awaiting review"),
        (
            ("resolve", "{f}", "r1:pay:0", "--as", "succeeded", "--by", "ops-1", "--value", "[bad"),
            "--value",
        ),
        (("show", "{f}", "r9:pay:0"), "no effect"),
        (("list", "{missing}"), "not found"),
    ],
)
def test_errors_are_reported_with_exit_code_2(folder, tmp_path, argv, message):
    argv = [a.format(f=folder, missing=tmp_path / "missing") for a in argv]
    code, _, err = _cli(*argv)
    assert code == 2
    assert message in err


def test_summary_counts_and_ages(folder):
    code, out, _ = _cli("summary", str(folder), "--json", "--now", "100")
    assert code == 0
    summary = json.loads(out)
    assert summary["counts"] == {"escalated": 1, "in_flight": 1}
    assert summary["oldest_age_seconds"] == {"escalated": 90.0, "in_flight": 80.0}
    code, out, _ = _cli("summary", str(folder))
    assert code == 0
    assert "escalated: 1" in out


def test_resolve_without_leases_refuses_an_effect_written_under_a_lease(folder, tmp_path):
    store = FileEffectStore(folder)
    record = advance(
        None,
        S.IN_FLIGHT,
        key="r3:pay:0",
        run_id="r3",
        transition="pay",
        now=30.0,
        token=1,
        leased=True,
    )
    store.put(record)
    for state in (S.UNKNOWN, S.ESCALATED):
        record = advance(record, state, now=30.0)
        store.put(record)
    leases = tmp_path / "leases"
    held = FileRunCoordinator(leases).acquire("r3", 60.0)
    code, _, err = _cli("resolve", str(folder), "r3:pay:0", "--as", "failed", "--by", "ops-1")
    assert code == 2
    assert "--leases" in err
    assert FileEffectStore(folder).get("r3:pay:0").state is S.ESCALATED
    FileRunCoordinator(leases).release(held)
    code, _, _ = _cli(
        "resolve",
        str(folder),
        "r3:pay:0",
        "--as",
        "failed",
        "--by",
        "ops-1",
        "--leases",
        str(leases),
    )
    assert code == 0


def test_resolve_with_a_missing_leases_directory_writes_nothing(folder, tmp_path):
    missing = tmp_path / "no-such-leases"
    code, _, err = _cli(
        "resolve",
        str(folder),
        "r1:pay:0",
        "--as",
        "failed",
        "--by",
        "ops-1",
        "--leases",
        str(missing),
    )
    assert code == 2
    assert "not found" in err
    assert not missing.exists()  # no coordinator folder created by mistake
    assert FileEffectStore(folder).get("r1:pay:0").state is S.ESCALATED


NET = {
    "net": {
        "places": ["start", "paid"],
        "initial": {"start": 1},
        "terminal": ["paid"],
        "transitions": {
            "pay": {"pre": {"start": 1}, "post": {"paid": 1}, "executor": "bank", "max_calls": 0}
        },
    }
}


def _paused_run(tmp_path, coordinator):
    """A run paused on an effect that timed out; returns its effect store."""
    from petri_decide import EffectReviewRequired, FileCheckpointStore, Idempotent, Orchestrator

    store = FileEffectStore(tmp_path / "effects")

    def bank(task):
        raise TimeoutError("synthetic timeout")

    bank.sends_to_llm = False
    options = {"coordinator": coordinator} if coordinator is not None else {}
    with (
        Orchestrator(
            NET,
            executors={"bank": Idempotent(bank, store)},
            checkpoints=FileCheckpointStore(tmp_path / "cp"),
            **options,
        ) as orch,
        pytest.raises(EffectReviewRequired, match="awaits a human decision"),
    ):
        orch.run("synthetic request", run_id="r1")
    return store


def test_resolve_without_leases_accepts_an_effect_written_without_a_coordinator(tmp_path):
    store = _paused_run(tmp_path, None)
    record = store.get("r1:pay:0")
    assert (record.state, record.token, record.leased) == (S.ESCALATED, 1, False)
    code, _, err = _cli(
        "resolve", str(tmp_path / "effects"), "r1:pay:0", "--as", "failed", "--by", "ops-1"
    )
    assert code == 0, err
    assert FileEffectStore(tmp_path / "effects").get("r1:pay:0").state is S.FAILED_PERMANENT


def test_resolve_without_leases_refuses_an_effect_written_under_a_real_lease(tmp_path):
    leases = tmp_path / "leases"
    store = _paused_run(tmp_path, FileRunCoordinator(leases))
    record = store.get("r1:pay:0")
    assert (record.state, record.token, record.leased) == (S.ESCALATED, 1, True)
    code, _, err = _cli(
        "resolve", str(tmp_path / "effects"), "r1:pay:0", "--as", "failed", "--by", "ops-1"
    )
    assert code == 2
    assert "--leases" in err
    assert FileEffectStore(tmp_path / "effects").get("r1:pay:0").state is S.ESCALATED
    code, _, err = _cli(
        "resolve",
        str(tmp_path / "effects"),
        "r1:pay:0",
        "--as",
        "failed",
        "--by",
        "ops-1",
        "--leases",
        str(leases),
    )
    assert code == 0, err


def test_resolve_refuses_a_leases_directory_that_does_not_know_the_run(tmp_path):
    store = _paused_run(tmp_path, FileRunCoordinator(tmp_path / "leases"))
    other = tmp_path / "hand-made"
    other.mkdir()
    code, _, err = _cli(
        "resolve",
        str(tmp_path / "effects"),
        "r1:pay:0",
        "--as",
        "failed",
        "--by",
        "ops-1",
        "--leases",
        str(other),
    )
    assert code == 2
    assert "no lease record" in err
    assert list(other.iterdir()) == []
    assert store.get("r1:pay:0").state is S.ESCALATED


def test_an_older_record_without_the_origin_field_still_loads(tmp_path):
    store = FileEffectStore(tmp_path / "effects")
    _escalate(store, "r1:pay:0")
    path = store._path("r1:pay:0")
    raw = json.loads(path.read_text("utf-8"))
    assert "leased" not in raw
    raw["token"] = 1  # as written by the previous version without a coordinator
    path.write_text(json.dumps(raw), "utf-8")
    assert store.get("r1:pay:0").leased is None
    code, _, err = _cli(
        "resolve", str(tmp_path / "effects"), "r1:pay:0", "--as", "failed", "--by", "ops-1"
    )
    assert code == 0, err
