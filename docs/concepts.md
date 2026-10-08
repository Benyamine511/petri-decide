# Concepts

## Principle

A workflow is a **Petri net**: places (states), tokens (where the work stands) and
transitions (what can happen). The net is the *skeleton* of the system: it fixes what can
happen, in which order, with which approvals. The non-deterministic parts (router, LLM,
humans) are only possible outcomes of it.

Since the engine and the verifier use **the same step function**
(`petri_decide.net.engine`), what is proven is exactly what is executed.

## Transition roles

The role is deduced from the configuration:

| Role | Recognized by | Who chooses |
|---|---|---|
| `route` | referenced by a label, `fallback` or `error` of a decision point | the gate of that point |
| `execute` | has an `executor` key | the executor: success, typed outcome or failure |
| `alternative` | referenced by `on_failure` or `outcomes` | never on its own: it is an outcome |
| `approve` / `reject` | has `human: approve` or `human: reject` | the policy of its `reviewer` |
| `plain` | everything else | the engine, by priority then declaration order |

An outcome (`alternative`, `reject`) always has the **same `pre`** as the transition it is
an outcome of: it consumes the same tokens.

## The one-step rule

1. If the source place of a decision point is marked, that point decides (points are
   taken in declaration order). If the chosen route cannot fire (budget exhausted), the
   decision falls back to `fallback`.
2. Otherwise, the choosable transition with the highest `priority` (then the first
   declared) fires. If it is an executor, the other fireable executors that are
   **independent** (no common input place) fire in the same batch, in parallel. Their
   results are applied in batch order: decreasing `priority`, then declaration order (the
   last one applied provides `task.output`). Two executors of the same batch cannot write
   the same `store` key: `verify` reports it (violation `store_conflict`), so the
   orchestrator refuses to start. When the conflict is **certain** from the structure
   alone (exclusive inputs produced at once by the same transition, or present from the
   start), it is refused at load time (`ConfigError`), even with `require_verified=False`.
3. If nothing can fire, the run is over. Exactly one terminal token must then remain, and
   no token outside the budget places.

## The three outcomes of an executor

<!-- doc-test: fragment (context variables: LIMIT, bank_available) -->
```python
from petri_decide import ExecutionError, Outcome, TaskView


def pay(task: TaskView):
    if task.data["amount"] > LIMIT:
        return Outcome("over_limit", {"amount": task.data["amount"]})  # business decision
    if not bank_available():
        raise ExecutionError("bank unavailable")  # technical failure
    return {"transfer": task.data["amount"]}  # success
```

```yaml
pay_claim:     {pre: {pay: 1}, post: {paid: 1}, executor: payment,
                outcomes: {over_limit: over_limit}, on_failure: payment_error}
over_limit:    {pre: {pay: 1}, post: {manager_review: 1}}
payment_error: {pre: {pay: 1}, post: {manager_review: 1}}
```

## Budgets and retries

Retries are never hidden inside an executor: they go through the net, hence through the
proof. A budget is a pair of places whose sum is constant:

```yaml
budgets: [{pool: budget_llm, used: used_llm}]
relaunch: {pre: {retry: 1, budget_llm: 1}, post: {llm: 1, used_llm: 1}, priority: 1}
give_up:  {pre: {retry: 1}, post: {review: 1}}
```

## Fan-out and fan-in

A transition whose `post` marks several places opens parallel branches; a transition
whose `pre` requires several places closes them. For every possible combination of
failures, a degraded branch is needed: otherwise `verify` reports a deadlock and gives the
witness path (see `examples/claims/claims.yaml`).
