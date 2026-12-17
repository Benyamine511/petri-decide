# Migrating to 0.9.0 (from 0.8.1)

0.9.0 hardens petri-decide for production: versioned state files with a freshness
record, an opt-in `production-strict` profile, a conformance kit for adapters, a run
coordinator with leases and fencing tokens (one host) and an explicit lifecycle for
external effects. Workflows kept as they are run with the default profile, which keeps
the 0.8.1 behaviour apart from the rows marked **behaviour change** below.

**Upgrade checklist**

1. Finish or pause the active runs, keep a copy of the checkpoint folder, then upgrade.
   0.9.0 reads and resumes 0.8.1 checkpoints, receipts and audits unchanged.
2. Optional: rewrite the 0.8.1 checkpoints in the current format, after the checks of a
   resumption and without executing anything:
   `petri-decide migrate-checkpoints CONFIG --checkpoints DIR --audit FILE`
   (`--allow-unchecked` migrates without the audit, with a warning). Required before
   resuming them under `production-strict`.
3. If an `on_failure` branch of yours handled a `ReceiptError`: it is no longer taken
   (see the table). Make sure unreadable receipts are repaired, not deleted.
4. Run `petri-decide verify` and `petri-decide doctor` again; try
   `petri-decide doctor --profile production-strict` to see what the strict profile
   would refuse.
5. Do not downgrade to 0.8.1 while runs written by 0.9.0 are active: 0.8.1 refuses a
   `checkpoint@3`.

| Change | Effect | To adapt |
|---|---|---|
| **Behaviour change: `ReceiptError` stops the run** | an unreadable receipt, effect record or list of begun effects leaves `run` / `resume` with `ReceiptError`; the `on_failure` branch is not taken, the executor is not called | repair or restore the file, then `resume`; do not delete it (docs/idempotency.md) |
| **Behaviour change: `effects resolve` refuses** | without `--leases`, an effect written under a coordinator's lease is refused, as is a `--leases` folder that is missing or holds no lease of the run | pass the coordinator's lease folder with `--leases` |
| **Checkpoint format `checkpoint@3` and freshness record** | resumption refuses a checkpoint older than the last one written for its run (`StaleCheckpointError`, a `CheckpointError`) | resume from the latest checkpoint, or restart under a new `run_id` |
| **`verify_audit` is stricter** | an event after the `run_finished` of its run is an error | none for audits written by normal runs |
| `production-strict` profile (opt-in) | refuses weak production settings, listing every failing check in one `StrictProfileError` | set `profile: production-strict`; justify any exception in `strict_exceptions` |
| Run coordinator (`coordinator=`, `lease_ttl=`) | leases and fencing tokens between processes of **one host** | optional; required by `production-strict` with a checkpoint store |
| Effect lifecycle (`Idempotent(executor, FileEffectStore(DIR), reconciler=...)`) | an effect whose outcome is unknown is never sent again blindly; it is reconciled or waits for a person (`EffectReviewRequired`) | optional; `Idempotent` with a receipt store is unchanged |
| Conformance kit (`petri_decide.testing`) | contracts that third-party adapters run in their own tests | optional (docs/conformance.md) |

Limits: one host only for the coordinator; no exactly-once guarantee for external
effects. See the [CHANGELOG](../CHANGELOG.md) for the full list.
