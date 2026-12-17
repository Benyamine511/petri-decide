# 0005 — Explicit versioning and migrations of durable formats

## Context

Durable formats carry a name with a version suffix (`checkpoint@2`, `receipt@1`,
`audit-head@1`); checkpoints also store the writer's package version. There are no
explicit migration functions, no compatibility fixtures per format, and checkpoints
carry no generation, so the freshness of a checkpoint cannot be checked.

## Decision

Every durable object gets an envelope: `format`, `format_version`, `writer`,
`config_hash` where relevant, `migrated_from` when migrated; checkpoints get a
monotonic `generation`. Readers accept N−1 (0.8.1 formats) and N−2 when possible,
migrate explicitly, and refuse unknown future versions with an actionable error.
Fixtures written by 0.8.1 are committed and resumed in tests. A rollback procedure (and
its limits) is documented.

## Consequences

Upgrades with active runs become testable. Old checkpoints remain readable; downgrading
the package after a migration is not supported unless documented per version.

## Status

Accepted; implemented in 0.9.0: helper
`petri_decide.persistence.formats`, `checkpoint@3`, optional `format_version`/`writer`
on receipts and audit heads, audit format declared in `run_started`, 0.8.1 fixtures and
tests, `migrate-checkpoints`. Calibration and label-bias files keep their shape (their
fingerprint is published in provenance). Outbox, effect states and anchoring exports do
not exist yet. Details and measurements: `docs/production/05-durable-formats.md`.
