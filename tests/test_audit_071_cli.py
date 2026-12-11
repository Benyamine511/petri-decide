"""CLI bugs found by the full-framework audit of the published 0.7.1 (fixed in 0.8.0.dev0).

B3: ``evaluate CONFIG EVAL --router X`` crashed (TypeError traceback) when ``routing:``
is a single mapping, the form ``petri-decide init`` writes.
B5: ``run --concurrency 0`` or ``-3`` was accepted.
B6: ``--allow-approve-all`` had no effect on a configured ``approve_all`` (the reference
workflow): ``run`` approved every review with a warning and exit code 0.
"""

from __future__ import annotations

import json

import pytest
import yaml

from helpers import TEMPLATE
from test_cli import call


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.delenv("PETRI_AUDIT_KEY", raising=False)
    target = tmp_path / "demo"
    assert call("init", target)[0] == 0
    return target


# -- B3 -------------------------------------------------------------------------------------


def test_evaluate_router_on_the_scaffolded_single_mapping_routing(project):
    config = project / "workflow.yaml"
    assert isinstance(yaml.safe_load(config.read_text(encoding="utf-8"))["routing"], dict)
    code, out, err = call(
        "evaluate", config, project / "labeled_eval.jsonl", "--router", "keyword", "--json"
    )
    assert code == 0, err
    assert "Traceback" not in err
    rows = json.loads(out)["routers"]
    assert [row["router"] for row in rows] == ["keyword"]
    assert "report" in rows[0], rows[0]


def test_evaluate_compares_routers_on_single_mapping_routing(project):
    code, out, err = call(
        "evaluate",
        project / "workflow.yaml",
        project / "labeled_eval.jsonl",
        "--router",
        "keyword",
        "--router",
        '{"type": "keyword"}',
        "--json",
    )
    assert code == 0, err
    assert [("report" in row) for row in json.loads(out)["routers"]] == [True, True]


def test_evaluate_router_with_an_unknown_point_on_single_mapping_routing(project):
    code, _, err = call(
        "evaluate",
        project / "workflow.yaml",
        project / "labeled_eval.jsonl",
        "--router",
        "keyword",
        "--point",
        "nope",
    )
    assert code == 2 and "unknown decision point" in err and "Traceback" not in err


# -- B5 -------------------------------------------------------------------------------------


@pytest.mark.parametrize("value", ["0", "-3"])
def test_run_refuses_a_concurrency_below_one(project, value):
    code, out, err = call(
        "run",
        project / "workflow.yaml",
        project / "requests.jsonl",
        "--concurrency",
        value,
        "--allow-approve-all",
    )
    assert code == 2 and out == ""
    assert "--concurrency" in err and "at least 1" in err


def test_run_accepts_a_concurrency_of_one(project):
    code, out, _ = call(
        "run",
        project / "workflow.yaml",
        project / "requests.jsonl",
        "--concurrency",
        "1",
        "--allow-approve-all",
    )
    assert code == 0 and out.count('"final_state"') == 3


# -- B6 -------------------------------------------------------------------------------------


def test_run_refuses_a_configured_approve_all_without_the_flag(project):
    code, out, err = call("run", project / "workflow.yaml", project / "requests.jsonl")
    assert code == 2 and out == ""
    assert "reviewer(s) default" in err and "approve_all" in err
    assert "--allow-approve-all" in err


def test_run_accepts_a_configured_approve_all_with_the_flag(project):
    code, out, err = call(
        "run", project / "workflow.yaml", project / "requests.jsonl", "--allow-approve-all"
    )
    assert code == 0 and out.count('"final_state"') == 3
    assert "warning: reviewer 'default'" in err


def test_reference_template_needs_the_flag_too():
    code, _, err = call("run", TEMPLATE, "Résume ce texte.")
    assert code == 2 and "--allow-approve-all" in err
