# Verification

```bash
petri-decide verify workflow.yaml          # exit code 0 if everything is proven and checked
```

## What is proven

The exploration walks through **all** reachable markings with the same step function as
the engine, enumerating every possible outcome: each label, fallback and error of each
decision point; success, typed outcomes and failure of each executor; approval and
rejection of each review.

| Property | Meaning |
|---|---|
| no deadlock | every run ends with a single terminal token and no orphan token |
| termination | no cycle: no infinite run |
| budget conservation | `pool + used` constant in every state |
| `max_fires` | the longest possible run does not exceed the safeguard |
| `max_calls` | the most expensive run does not exceed the declared call bound |
| confirmed success (0.7.0) | each place of `net.success` is reached only after one of its confirming executions succeeded, with no executor failure (`on_failure`) since; a human approval, a route or a plain transition never confirms (violation `success_unconfirmed`) |
| `store` without collision | two executors of the same parallel batch never write the same `store` key (violation `store_conflict`); cases that are certain from the structure are refused at load time (`ConfigError`) |

**What a confirmed success does not prove.** The proof is about the net: it says that
`paid` follows a successful `pay_claim`, not that the executor paid the right amount, nor
that a business rule was respected. "Successful" means: the executor returned (and, with
`require_output: true`, returned something non-empty). Check the content with output
validation and tests of your executors.

Each violation comes with a **witness path**: the sequence of transitions that leads to it
from the initial state.

```
✗ deadlock: run stuck, tokens left: {'fraud_failed': 1, 'coverage_failed': 1}
    witness: route_complet → fraud_error → coverage_error
```

**Warnings** report what is not a violation but deserves attention: a transition never
fireable, a terminal place never reached, an executor without `on_failure`, a decision
point without an `error` transition.

The **control examples** (`examples` of the decision points) check that known texts go to
the expected route with the configured router.

## At startup

`Orchestrator(...)` refuses to start if the proof fails (`VerificationError`, with the
report in `.report`). `require_verified=False` allows it, for tooling only.

## What is not proven

- the correctness of model answers and of routing (it is measured: `calibrate`);
- an executor without `on_failure`: its failure stops the run with a `RunError`;
- a decision point without `error`: a malformed input stops the run (`MalformedInput`);
- stops outside the net: failing audit destination or checkpoint storage
  (*fail-closed*), run already in progress (`RunLockedError`), budget overrun declared
  afterwards by an executor (`RunError`);
- uncounted model calls (custom code that calls neither `task.charge()` nor
  `task.record()`): the `max_calls` bounds only cover counted calls;
- external side effects of executors (payment, e-mail...);
- resources shared **between** runs (a common global budget is not modeled).

The exploration is exhaustive: beyond 200,000 states, it stops with a `state_limit`
violation rather than give false assurance. The limit is checked at every state produced,
including while enumerating the outcomes of a batch: a batch of k executors with
`on_failure` (2^k combinations) stops as soon as the limit is reached, without first
building the complete list.
