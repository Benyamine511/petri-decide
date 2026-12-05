"""petri-decide hello world: no model, no key (python examples/hello.py)."""

from petri_decide import example_config, load

workflow = load(example_config())  # bundled reference workflow, proven at load time
for text in ("Résume ce paragraphe.", "Compare les offres A et B et recommande la meilleure."):
    result = workflow.run(text)
    print(f"{text} -> {result.final_state} ({' > '.join(result.path)})")
