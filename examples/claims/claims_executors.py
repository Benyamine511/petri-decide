"""Executors of the insurance claims example (simple rules, no model).

The data keys (``montant``, ``fraude``, ``couverture``), the outcome ``plafond`` and the
summary texts are French data read by ``claims.yaml``. In production, ``synthesis``
would be an LLM, for example:
``{type: openai, model: "qwen2.5:7b", base_url: "http://localhost:11434/v1"}``.
"""

from petri_decide import Outcome, TaskView

LIMIT = 10_000.0


def fraud_score(task: TaskView) -> float:
    """Fraud score between 0 and 1 (high amount, suspicious clues)."""
    amount = float(task.data.get("montant", 0))
    suspect = any(w in task.text.lower() for w in ("nuit", "aucun témoin", "espèces"))
    return round(min(1.0, amount / 20_000 + (0.5 if suspect else 0.0)), 2)


def coverage(task: TaskView) -> str:
    """Applicable cover or exclusion."""
    return "exclu" if "incendie criminel" in task.text.lower() else "couvert"


def synthesis(task: TaskView) -> str:
    """Summary read by the second decision point (declares a model call)."""
    task.charge(1)
    risk = "risque élevé" if task.data["fraude"] >= 0.5 else "risque faible"
    cover = "exclusion" if task.data["couverture"] == "exclu" else "garantie applicable"
    return f"{risk} ; {cover}"


def payment(task: TaskView) -> object:
    """Pay, or return the business outcome "plafond" beyond the limit."""
    amount = float(task.data.get("montant", 0))
    if amount > LIMIT:
        return Outcome("plafond", {"montant": amount})
    return {"virement": amount}


def payment_over_limit(task: TaskView) -> object:
    """Pay an amount over the limit, once the manager approved it."""
    return {"virement": float(task.data.get("montant", 0)), "approuve_par": "manager"}
