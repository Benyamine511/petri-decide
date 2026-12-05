"""Quick start: the reference workflow with Python executors.

Run:  python examples/quickstart.py
"""

from pathlib import Path

from petri_decide import ExecutionError, MemoryAuditSink, Orchestrator, TaskView


def agent(task: TaskView) -> str:
    """Simple processing (no model)."""
    return f"processed: {task.text}"


def llm(task: TaskView) -> str:
    """Stands in for a real LLM: fails on the first attempt to show the budgeted retry."""
    task.charge(1)  # declares the call: the max_calls bound is enforced
    if not task.errors:
        raise ExecutionError("invalid output (simulated)")
    return "Recommendation: offer B (cheaper, same guarantees)."


def main() -> None:
    """Verify the reference workflow, then run three requests."""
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
        print(f"{text!r}\n  -> {result.final_state} via {' > '.join(result.path)}")
        print(
            f"  output: {result.output!r} | calls: {result.calls} | errors: {list(result.errors)}"
        )
    print(f"\n{len(audit.events)} audit events (without any raw data).")


if __name__ == "__main__":
    main()
