# 0009 — Checkpoint freshness and terminal `run_finished`

## Context

A checkpoint signed with the audit key proves who wrote it, not that it is the latest
one for its run, and `verify_audit` did not treat `run_finished` as terminal. Security
reports go through the private channel of `SECURITY.md`.

## Decision

1. `verify_audit` reports any event of a run after its `run_finished` as an error, and
   a `run_resumed` whose signed checkpoint generation is not newer than an earlier
   resumption of the same run.
2. Checkpoints carry a monotonic `generation` (ADR 0005) bound by the MAC. Stores that
   implement `SupportsFreshness` (file and memory stores) keep a signed freshness record
   per run, written after each checkpoint; resumption refuses an older checkpoint, a
   non-final checkpoint of a finished run, or a `checkpoint@3` without record
   (`StaleCheckpointError`). The coordinator of ADR 0003 will carry the same generation
   with fencing.
3. A store without freshness record only has the audit-side detection; the
   `production-strict` profile (ADR 0006) refuses it when resumption is used.
4. Resumption and migration read the run's audit when a destination can read it back
   (JSON Lines file, `DbApiAuditSink`; any other one is refused under
   `production-strict`, check `audit_without_history`) and
   refuse a checkpoint that it shows to be earlier than the run (run finished, events
   beyond the checkpoint's reserved seq, generation not advancing past a recorded
   resumption). A run written by 0.8.1 gets its record the first time it is touched;
   migration requires the audit (or an explicit `allow_unchecked`); the
   `production-strict` profile resumes only migrated checkpoints.

## Consequences

Putting back an earlier checkpoint alone is refused at resumption; with the run's JSON
Lines audit configured, a checkpoint restored together with its record is refused too.
Remaining: a restoration that also rolls the audit back to the same point, or an audit
not readable at resumption (rotated file, database or custom sink); external anchors
(roadmap item 11) narrow it. Without audit key the record is only fingerprinted, hence
forgeable by anyone who can write the store. `verify_audit` results change for
files that contain events after `run_finished` (never produced by a normal run): the
release notes say so. Measured cost of the record: about 1.3 ms per run with file
checkpoints on the reference box (`docs/production/05-durable-formats.md` §6).

## Status

Accepted; items 1 to 4 implemented in 0.9.0; item 3 is the `checkpoint_store_without_freshness` check of the
`production-strict` profile (ADR 0006). The coordinator part of item 2 depends on
ADR 0003 (priority 5).
