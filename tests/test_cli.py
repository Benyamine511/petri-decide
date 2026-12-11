"""Command line: each command and its exit codes."""

import csv
import io
import json

import pytest

from helpers import EXAMPLES, TEMPLATE, load_yaml
from petri_decide import FileCheckpointStore, Orchestrator, __version__
from petri_decide.cli import main


def call(*args):
    out, err = io.StringIO(), io.StringIO()
    code = main([str(a) for a in args], out=out, err=err)
    return code, out.getvalue(), err.getvalue()


def test_init(tmp_path):
    target = tmp_path / "w.yaml"
    assert call("init", target)[0] == 0 and target.read_text() == TEMPLATE.read_text()
    code, _, err = call("init", target)
    assert code == 2 and "already exists" in err
    assert call("init", target, "--force")[0] == 0


def test_verify(tmp_path):
    code, out, _ = call("verify", TEMPLATE)
    assert code == 0 and "OK" in out
    code, out, _ = call("verify", TEMPLATE, "--json")
    assert code == 0 and json.loads(out)["ok"] is True
    raw = load_yaml(TEMPLATE)
    raw["routing"]["examples"] = [{"text": "Bonjour", "expect": "simple"}]
    broken = tmp_path / "broken.json"
    broken.write_text(json.dumps(raw))
    assert call("verify", broken)[0] == 1
    assert call("verify", broken, "--no-smoke")[0] == 0
    code, _, err = call("verify", tmp_path / "absent.yaml")
    assert code == 2 and "error" in err


def test_try():
    code, out, _ = call("try", TEMPLATE, "Compare A et B et recommande.")
    assert code == 0 and "label       : complexe" in out and "transition  : route_llm" in out
    code, out, _ = call("try", TEMPLATE, "Bonjour")
    assert "(fallback)" in out


def test_run_text_to_stdout():
    code, out, _ = call("run", TEMPLATE, "Résume ce texte.", "--allow-approve-all")
    assert code == 0 and json.loads(out)["final_state"] == "deployed"


def test_run_jsonl_with_csv_audit_and_checkpoints(tmp_path):
    out_csv, audit, checkpoints = tmp_path / "r.csv", tmp_path / "a.jsonl", tmp_path / "ck"
    code, out, _ = call(
        "run",
        TEMPLATE,
        EXAMPLES / "requests.jsonl",
        "--out",
        out_csv,
        "--audit",
        audit,
        "--checkpoints",
        checkpoints,
        "--concurrency",
        2,
        "--allow-approve-all",
    )
    assert code == 0 and "3/3" in out
    with out_csv.open() as handle:
        rows = list(csv.reader(handle))
    assert rows[0][:3] == ["id", "run_id", "final_state"] and [r[0] for r in rows[1:]] == [
        "d1",
        "d2",
        "d3",
    ]
    assert audit.read_text().count("run_finished") == 3
    assert len(list(checkpoints.glob("*.json"))) == 3


def test_run_jsonl_to_jsonl_and_errors(tmp_path):
    out_jsonl = tmp_path / "r.jsonl"
    assert (
        call(
            "run", TEMPLATE, EXAMPLES / "requests.jsonl", "--out", out_jsonl, "--allow-approve-all"
        )[0]
        == 0
    )
    assert len(out_jsonl.read_text().splitlines()) == 3
    bad = tmp_path / "bad.jsonl"
    bad.write_text("pas du json\n")
    assert call("run", TEMPLATE, bad, "--allow-approve-all")[0] == 2

    (tmp_path / "boom.py").write_text("def run(task):\n    raise RuntimeError('panne')\n")
    raw = load_yaml(TEMPLATE)
    raw["executors"]["agent"] = {"type": "python", "callable": "boom:run"}
    config = tmp_path / "w.json"
    config.write_text(json.dumps(raw))
    code, out, _ = call("run", config, "Résume ce texte.", "--allow-approve-all")
    assert code == 0 and '"final_state": "failed"' in out  # on_failure (0.7.0)
    # Without on_failure, the failure stops the run.
    del raw["net"]["transitions"]["run_simple"]["on_failure"]
    del raw["net"]["transitions"]["simple_failed"]
    config.write_text(json.dumps(raw))
    code, out, _ = call("run", config, "Résume ce texte.", "--allow-approve-all")
    assert code == 1 and "RunError" in out


def test_resume(tmp_path):
    class Crash(BaseException):
        pass

    def crashing(task):
        raise Crash()

    store = FileCheckpointStore(tmp_path)
    with pytest.raises(Crash):
        Orchestrator(TEMPLATE, executors={"llm": crashing}, checkpoints=store).run(
            "Compare A et B et recommande.", run_id="cli-run"
        )
    code, out, _ = call(
        "resume", TEMPLATE, "cli-run", "--checkpoints", tmp_path, "--allow-approve-all"
    )
    assert code == 0 and json.loads(out)["final_state"] == "deployed"
    assert (
        call("resume", TEMPLATE, "absent", "--checkpoints", tmp_path, "--allow-approve-all")[0] == 2
    )


def test_calibrate(tmp_path):
    code, out, _ = call("calibrate", TEMPLATE, EXAMPLES / "labeled.jsonl")
    assert code == 0 and "coverage" in out
    target = tmp_path / "c.json"
    code, out, _ = call(
        "calibrate",
        TEMPLATE,
        EXAMPLES / "labeled.jsonl",
        "--conformal",
        "--alpha",
        "0.2",
        "--out",
        target,
        "--eval",
        EXAMPLES / "labeled_eval.jsonl",
    )
    assert code == 0 and target.exists() and "Evaluation" in out and "conformal:" in out
    assert call("calibrate", TEMPLATE, EXAMPLES / "labeled.jsonl", "--point", "nope")[0] == 2


def test_version(capsys):
    with pytest.raises(SystemExit):
        main(["--version"])
    assert __version__ in capsys.readouterr().out
