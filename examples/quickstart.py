"""Démarrage rapide : le workflow de référence avec des exécutants Python.

Lancer :  python examples/quickstart.py
"""

from pathlib import Path

from petri_decide import ExecutionError, MemoryAuditSink, Orchestrator, TaskView


def agent(task: TaskView) -> str:
    """Traitement simple (sans modèle)."""
    return f"traité : {task.text}"


def llm(task: TaskView) -> str:
    """Remplace un vrai LLM : échoue au premier essai pour montrer la reprise budgétée."""
    task.charge(1)  # déclare l'appel : la borne max_calls est appliquée
    if not task.errors:
        raise ExecutionError("sortie invalide (simulée)")
    return "Recommandation : offre B (moins chère, mêmes garanties)."


def main() -> None:
    """Vérifie le workflow de référence puis exécute trois demandes."""
    audit = MemoryAuditSink()
    orch = Orchestrator(
        Path(__file__).parent / "workflow.yaml",
        executors={"agent": agent, "llm": llm},
        audit=audit,
    )
    print(orch.verify().summary(), end="\n\n")
    for text in (
        "Résume ce paragraphe en deux phrases.",
        "Compare les offres A et B et recommande la meilleure.",
        "Bonjour",
    ):
        result = orch.run(text)
        print(f"{text!r}\n  → {result.final_state} via {' > '.join(result.path)}")
        print(
            f"  sortie : {result.output!r} | appels : {result.calls}"
            f" | erreurs : {list(result.errors)}"
        )
    print(f"\n{len(audit.events)} événements d'audit (sans aucune donnée brute).")


if __name__ == "__main__":
    main()
