"""Internal components of the :class:`~petri_decide.Orchestrator` (0.5.1, RevueCode m10).

- :mod:`.state`: state of a run in progress, outcome of an execution, counters;
- :mod:`.assembly`: construction of the gates, executors, reviewers, hooks and egress
  guard from the configuration;
- :mod:`.emitter`: audit events (sequence numbers, chaining, sinks);
- :mod:`.checkpoints`: checkpoints (save, integrity, restore), run claims, retention;
- :mod:`.batch`: execution steps (budgets, parallel batch, commit, hooks).

Nothing here is public API: the package may change in any release.
"""

__all__: list[str] = []
