"""Example with a real OpenAI-compatible LLM (Scaleway by default).

    export SCW_SECRET_KEY=...        # PowerShell: $env:SCW_SECRET_KEY = "..."
    python examples/llm/run_llm.py

A single request reaches the LLM (the comparison); the summary goes through the simple
executor and "Bonjour" goes to human review. Another provider: generate the workflow again
with ``petri-decide init --template openai --provider openai|mistral|ollama``, or change
``base_url``, ``model`` and ``api_key_env`` in workflow.yaml. The requests are French data.
"""

from __future__ import annotations

import sys
from pathlib import Path

import petri_decide
from petri_decide.doctor import diagnose

WORKFLOW = Path(__file__).with_name("workflow.yaml")
REQUESTS = (
    "Compare les offres A (29 €/mois, engagement 12 mois) et B (35 €/mois, sans "
    "engagement) pour une PME de 5 personnes, et recommande la meilleure.",
    "Résume ce paragraphe en deux phrases.",
    "Bonjour",
)


def main() -> int:
    """Diagnosis, then one real request to the LLM; exit code 0 if all goes well."""
    # Offline diagnosis: key present? workflow proven? (no request sent)
    report = diagnose(WORKFLOW)
    if not report.ok:
        for check in report.checks:
            if check.status == "error":
                print(f"x {check.name}: {check.message}", file=sys.stderr)
        return 1
    workflow = petri_decide.load(WORKFLOW)
    for text in REQUESTS:
        result = workflow.run(text)
        print(f"\n{text}\n  -> {result.final_state} via {' > '.join(result.path)}")
        print(f"  LLM calls: {result.calls} | errors: {list(result.errors)}")
        print(f"  output: {result.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
