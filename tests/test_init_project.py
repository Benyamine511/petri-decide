"""Phase 4 (C): ``petri-decide init FOLDER`` creates a starter project.

Before 0.4: ``init`` only wrote the reference workflow; no calibration examples, no
``.env.example``, no LLM or GLiNER variant. ``init FILE.yaml`` (and ``init`` without
argument) keep exactly the old behavior.
"""

from __future__ import annotations

import json

import pytest
import yaml

from helpers import TEMPLATE
from petri_decide import ConfigError, load_config, verify_net
from petri_decide.scaffold import (
    PROVIDERS,
    TEMPLATES,
    render_project,
    render_workflow,
    write_project,
)
from test_cli import call

FILES = {
    "workflow.yaml",
    "requests.jsonl",
    "labeled.jsonl",
    "labeled_eval.jsonl",
    ".env.example",
    "README.md",
    ".gitignore",
}
COMBOS = [(t, None) for t in TEMPLATES] + [(t, p) for t in ("openai", "gliner") for p in PROVIDERS]


def test_default_variant_is_the_reference_template():
    assert render_workflow() == TEMPLATE.read_text(encoding="utf-8")


@pytest.mark.parametrize(("template", "provider"), COMBOS)
def test_every_variant_loads_and_is_proven(template, provider):
    text = render_workflow(template, provider)
    config = load_config(yaml.safe_load(text))
    report = verify_net(config.net)
    assert report.ok, report.summary()
    if template == "gliner":
        assert config.points[0].router["type"] == "gliner"
        assert config.points[0].tau == 0.4
    llm = config.executors["llm"]
    if provider is None and template != "openai":
        assert llm["type"] == "echo"
    else:
        chosen = PROVIDERS[provider or "scaleway"]
        assert llm["type"] == "openai"
        assert (llm["base_url"], llm["model"]) == (chosen.base_url, chosen.model)
        assert llm.get("api_key_env") == chosen.api_key_env
        assert "max_tokens" not in llm


def test_openai_variant_defaults_to_scaleway():
    llm = yaml.safe_load(render_workflow("openai"))["executors"]["llm"]
    assert llm["base_url"] == "https://api.scaleway.ai/v1"
    assert llm["model"] == "mistral-small-3.2-24b-instruct-2506"
    assert llm["api_key_env"] == "SCW_SECRET_KEY"


@pytest.mark.parametrize(("template", "provider"), COMBOS)
def test_env_example_never_contains_values(template, provider):
    files = render_project(template, provider)
    assert set(files) == FILES
    assignments = [
        line for line in files[".env.example"].splitlines() if line and not line.startswith("#")
    ]
    assert all(line.endswith("=") and line.count("=") == 1 for line in assignments)
    assert "PETRI_AUDIT_KEY=" in assignments
    chosen = PROVIDERS[provider or "scaleway"] if (provider or template == "openai") else None
    if chosen is not None and chosen.api_key_env:
        assert f"{chosen.api_key_env}=" in assignments
    assert ".env" in files[".gitignore"].splitlines()


def test_calibration_examples_are_valid_and_disjoint():
    files = render_project()
    labels = set(yaml.safe_load(files["workflow.yaml"])["routing"]["labels"])
    rows = {
        name: [json.loads(line) for line in files[name].splitlines()]
        for name in ("labeled.jsonl", "labeled_eval.jsonl")
    }
    assert len(rows["labeled.jsonl"]) >= 30 and len(rows["labeled_eval.jsonl"]) >= 15
    for items in rows.values():
        assert {item["label"] for item in items} == labels
    texts = [{item["text"] for item in items} for items in rows.values()]
    assert not texts[0] & texts[1]


def test_unknown_template_or_provider():
    with pytest.raises(ConfigError, match="unknown template 'rag'"):
        render_workflow("rag")
    with pytest.raises(ConfigError, match="unknown provider 'x'"):
        render_workflow("openai", "x")


def test_write_project_refuses_to_overwrite(tmp_path):
    written = write_project(tmp_path / "p", "openai")
    assert {p.name for p in written} == FILES
    assert b"\r\n" not in (tmp_path / "p" / "workflow.yaml").read_bytes()
    with pytest.raises(ConfigError, match="already contains"):
        write_project(tmp_path / "p")
    assert write_project(tmp_path / "p", force=True)


def test_cli_project_then_run_and_doctor(tmp_path, monkeypatch):
    monkeypatch.delenv("PETRI_AUDIT_KEY", raising=False)
    project = tmp_path / "demo"
    code, out, _ = call("init", project)
    assert code == 0 and "Project no-llm created" in out and "petri-decide doctor" in out
    code, out, _ = call("verify", project / "workflow.yaml")
    assert code == 0
    code, out, _ = call(
        "run", project / "workflow.yaml", project / "requests.jsonl", "--allow-approve-all"
    )
    assert code == 0 and out.count('"final_state"') == 3
    code, _, _ = call("doctor", project / "workflow.yaml")
    assert code == 0


def test_cli_openai_project_doctor_names_the_missing_variable(tmp_path, monkeypatch):
    monkeypatch.delenv("MISTRAL_API_KEY", raising=False)
    project = tmp_path / "llm"
    code, out, _ = call("init", project, "--template", "openai", "--provider", "mistral")
    assert code == 0 and "fill in MISTRAL_API_KEY" in out
    code, out, _ = call("doctor", project / "workflow.yaml")
    assert code == 1 and "variable MISTRAL_API_KEY absent" in out
    monkeypatch.setenv("MISTRAL_API_KEY", "valeur-factice-0123456789")
    code, out, _ = call("doctor", project / "workflow.yaml")
    assert code == 0 and "valeur-factice" not in out


def test_cli_init_file_keeps_the_old_behaviour(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert call("init")[0] == 0
    assert (tmp_path / "workflow.yaml").read_text(encoding="utf-8") == TEMPLATE.read_text(
        encoding="utf-8"
    )
    assert sorted(p.name for p in tmp_path.iterdir()) == ["workflow.yaml"]
    code, _, _ = call("init", "llm.yaml", "--template", "openai", "--provider", "ollama")
    assert code == 0
    assert "localhost:11434" in (tmp_path / "llm.yaml").read_text(encoding="utf-8")
