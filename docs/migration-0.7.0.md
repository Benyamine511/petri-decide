# Migrating to 0.7.0 (from 0.6.1)

0.7.0 makes the success states of a workflow mean what they say. In 0.6.1 a technical
failure could end on a success: in the reference workflow an LLM that always failed ended
on `deployed` (give up, review, automatic approval), and in the claims example a failing
payment ended on `paid`, as did an over-limit claim approved by the manager without any
payment being executed. Each row gives what to change; nothing here is needed for a
workflow you keep as it is, apart from the `approve_all` warning.

**Upgrade checklist**

1. Declare the success states of your nets: `net.success: [paid]`, or
   `net.success: {paid: [pay_claim]}` to name the executions that confirm them. Run
   `petri-decide verify`: every path that reaches a success after a failure, or without
   any confirming execution, is reported with its witness (`success_unconfirmed`).
2. Send the failures to a failure state (`failed`, `payment_failed`...) rather than to a
   review that may approve them, and the human hand-overs to a state that says so
   (`pending_review`).
3. Add `require_output: true` to the executions whose output is the result.
4. Replace `approve_all` in production; keep it for trials as
   `{type: approve_all, trial_only: true}`.
5. Declare `output_guard: {policy: block}` (or `redact`, `review`) so that executor
   outputs holding personal data or secrets are not kept; set `output_policy: allow` on
   the transitions whose output must keep them. Wrap external effects in `Idempotent`
   (docs/idempotency.md).

| Change | Effect | To adapt |
|---|---|---|
| New key `net.success` | `verify` proves that each success place is reached only after a confirming execution succeeded, with no executor failure since; a human approval never confirms. Not declared: no change | declare it; fix the paths `verify` reports |
| New key `require_output` (executor transitions) | an empty output (`None`, blank text, empty container) is a failure, which takes `on_failure` | add it where an output is the result |
| **`approve_all` warns** | building an orchestrator with an automatic reviewer (declared `approve_all`, or the implicit `default` reviewer) emits `AutoApprovalWarning` and a log line (0.8.0: the Python API still only warns; the command line `run`/`resume` refuses any automatic approval, `trial_only` included, without `--allow-approve-all`) | `{type: approve_all, trial_only: true}` for a trial; a real policy in production. To silence it without changing the configuration: `warnings.filterwarnings("ignore", category=AutoApprovalWarning)` |
| **Reference workflow** (`example_config()`, `petri-decide init`) | new terminal places `failed` and `pending_review`; `route_human` ends on `pending_review` (the request is handed over, nothing is produced automatically); `give_up` and a failing `run_simple` end on `failed`; `deployed` is a declared success state; `run_simple` and `run_llm` require an output; the reviewer is `approve_all` with `trial_only` | code that expected `deployed` after a fallback: `pending_review`; after an LLM given up: `failed`. A project created by `init` with 0.6.1 keeps its file |
| **Claims example** | a failing payment ends on `payment_failed`; the manager's approval of an over-limit claim leads to a payment (`pay_approved`, executor `payment_over_limit`) that must succeed before `paid`; the manager reviews with `reject_if_matches` instead of `approve_all` | — |
| `VerificationReport.success_states` | the success places proven; `summary()` adds a line | — |
| `JsonlAuditSink` and `FileCheckpointStore` private by default (POSIX) | a new audit file and its head are `0600`, the checkpoint folder `0700`; an existing file or folder with broader permissions is **tightened** on first use | a process of another user (log shipper, backup) that read the audit or the checkpoints: give it a group with `JsonlAuditSink(path, mode=0o640)` and `FileCheckpointStore(folder, private=False)`, or `mode=None` for the 0.6 behavior |
| New key `output_guard`, transition keys `output_policy`, `output_schema` | executor outputs inspected before they are kept; not declared: no change, a `verify` warning | declare it; `output_policy: allow` where personal data must be kept |
| Reference workflow and claims example declare `output_guard: {policy: block}` | an output with personal data or a secret ends on `failed` (reference) or `payment_failed`/the failure branch | `output_policy: allow` on the transition, or `redact` |
| New built-in detector `secret`; `BUILTIN_DETECTORS` holds it | usable in `routing.detectors` and `output_guard.detectors` | — |
| `task.idempotency_key`, `Idempotent`, receipt stores, `NotExecuted`, `OutcomeUnknown`, `ReceiptError` | new API; executors not wrapped behave as before (*at least once*) | wrap payments, e-mails and other external effects |
