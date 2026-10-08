"""Exemple avec un vrai LLM compatible OpenAI (Scaleway par défaut).

    export SCW_SECRET_KEY=...        # PowerShell : $env:SCW_SECRET_KEY = "..."
    python examples/llm/run_llm.py

Une seule demande atteint le LLM (la comparaison) ; le résumé passe par l'exécutant
simple et « Bonjour » part en revue humaine. Autre fournisseur : régénérez le workflow
avec ``petri-decide init --template openai --provider openai|mistral|ollama``, ou changez
``base_url``, ``model`` et ``api_key_env`` dans workflow.yaml.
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
    """Diagnostic, puis une requête réelle au LLM ; code de sortie 0 si tout va bien."""
    # Diagnostic sans réseau : clé présente ? workflow prouvé ? (aucune requête envoyée)
    report = diagnose(WORKFLOW)
    if not report.ok:
        for check in report.checks:
            if check.status == "error":
                print(f"✗ {check.name} : {check.message}", file=sys.stderr)
        return 1
    workflow = petri_decide.load(WORKFLOW)
    for text in REQUESTS:
        result = workflow.run(text)
        print(f"\n{text}\n  → {result.final_state} via {' > '.join(result.path)}")
        print(f"  appels LLM : {result.calls} | erreurs : {list(result.errors)}")
        print(f"  sortie : {result.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
