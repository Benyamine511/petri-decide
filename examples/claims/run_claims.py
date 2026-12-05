"""Insurance claims example: parallel fan-out, fan-in, second decision point.

Run:  python examples/claims/run_claims.py

The claim texts and data keys (``montant`` = amount, ``synthese`` = summary) are French.
"""

from pathlib import Path

from petri_decide import Orchestrator

SCENARIOS = [
    ("Bris de glace sur le pare-brise.", {"montant": 400}),
    ("Dégât des eaux dans la salle de bain.", {"montant": 3_000}),
    ("Vol de nuit, aucun témoin.", {"montant": 15_000}),
    ("Incendie criminel du garage.", {"montant": 8_000}),
    ("Contestation du montant de l'expertise.", {"montant": 1_200}),
]


def main() -> None:
    """Verify the workflow, then run each scenario."""
    orch = Orchestrator(Path(__file__).parent / "claims.yaml")
    print(orch.verify().summary(), end="\n\n")
    for text, data in SCENARIOS:
        r = orch.run(text, data=data)
        print(f"{text!r} ({data['montant']} €)\n  -> {r.final_state} via {' > '.join(r.path)}")
        if "synthese" in r.data:
            print(f"  summary: {r.data['synthese']}")


if __name__ == "__main__":
    main()
