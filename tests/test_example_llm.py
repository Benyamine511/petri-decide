"""Phase 4 (D): ready-to-use example with a real OpenAI-compatible LLM.

Checked here without network: workflow identical to ``init --template openai``, proven,
and a script that refuses to start (exit code 1, variable named, no request) without a
key. The real test is tests/test_real_llm.py.
"""

from __future__ import annotations

import os
import subprocess
import sys

from helpers import EXAMPLES, ROOT
from petri_decide import load
from petri_decide.scaffold import render_workflow

LLM = EXAMPLES / "llm"


def test_workflow_is_the_generated_openai_variant():
    assert (LLM / "workflow.yaml").read_text(encoding="utf-8") == render_workflow(
        "openai", "scaleway"
    )
    assert load(LLM / "workflow.yaml").verified


def test_script_stops_cleanly_without_key():
    env = {k: v for k, v in os.environ.items() if k != "SCW_SECRET_KEY"}
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.run(
        [sys.executable, str(LLM / "run_llm.py")],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        cwd=str(ROOT),
        timeout=60,
        check=False,
    )
    assert proc.returncode == 1 and proc.stdout == ""
    assert "SCW_SECRET_KEY absent" in proc.stderr


def test_script_runs_against_a_local_fake_server(tmp_path, monkeypatch):
    from fake_openai import FakeOpenAI

    workflow = (LLM / "workflow.yaml").read_text(encoding="utf-8")
    with FakeOpenAI(valid_keys={"cle-factice-0123456789"}, content="Offre B.") as fake:
        config = tmp_path / "workflow.yaml"
        config.write_text(
            workflow.replace("https://api.scaleway.ai/v1", fake.base_url), encoding="utf-8"
        )
        monkeypatch.setenv("SCW_SECRET_KEY", "cle-factice-0123456789")
        result = load(config).run("Compare les offres A et B et recommande la meilleure.")
        assert result.output == "Offre B." and result.calls == 1
        assert len(fake.requests) == 1
        body = fake.requests[0]["body"]
        assert body["model"] == "mistral-small-3.2-24b-instruct-2506"
        assert "max_tokens" not in body
