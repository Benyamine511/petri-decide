"""Hello world petri-decide : aucun modèle, aucune clé (python examples/hello.py)."""

from petri_decide import example_config, load

workflow = load(example_config())  # workflow de référence fourni, prouvé au chargement
for text in ("Résume ce paragraphe.", "Compare les offres A et B et recommande la meilleure."):
    result = workflow.run(text)
    print(f"{text} → {result.final_state} ({' > '.join(result.path)})")
