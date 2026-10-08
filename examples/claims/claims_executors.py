"""Exécutants de l'exemple « sinistres » (règles simples, sans modèle).

En production, ``synthesis`` serait un LLM, par exemple :
``{type: openai, model: "qwen2.5:7b", base_url: "http://localhost:11434/v1"}``.
"""

from petri_decide import Outcome, TaskView

PLAFOND = 10_000.0


def fraud_score(task: TaskView) -> float:
    """Score de fraude entre 0 et 1 (montant élevé, indices suspects)."""
    montant = float(task.data.get("montant", 0))
    suspect = any(w in task.text.lower() for w in ("nuit", "aucun témoin", "espèces"))
    return round(min(1.0, montant / 20_000 + (0.5 if suspect else 0.0)), 2)


def coverage(task: TaskView) -> str:
    """Garantie applicable ou exclusion."""
    return "exclu" if "incendie criminel" in task.text.lower() else "couvert"


def synthesis(task: TaskView) -> str:
    """Synthèse lue par le second point de décision (déclare un appel de modèle)."""
    task.charge(1)
    risque = "risque élevé" if task.data["fraude"] >= 0.5 else "risque faible"
    garantie = "exclusion" if task.data["couverture"] == "exclu" else "garantie applicable"
    return f"{risque} ; {garantie}"


def payment(task: TaskView) -> object:
    """Paie, ou renvoie l'issue métier « plafond » au-delà du plafond."""
    montant = float(task.data.get("montant", 0))
    if montant > PLAFOND:
        return Outcome("plafond", {"montant": montant})
    return {"virement": montant}
