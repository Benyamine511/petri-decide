"""Exemple « sinistres » : fan-out parallèle, fan-in, second point de décision.

Lancer :  python examples/claims/run_claims.py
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
    """Vérifie le workflow puis exécute chaque scénario."""
    orch = Orchestrator(Path(__file__).parent / "claims.yaml")
    print(orch.verify().summary(), end="\n\n")
    for text, data in SCENARIOS:
        r = orch.run(text, data=data)
        print(f"{text!r} ({data['montant']} €)\n  → {r.final_state} via {' > '.join(r.path)}")
        if "synthese" in r.data:
            print(f"  synthèse : {r.data['synthese']}")


if __name__ == "__main__":
    main()
