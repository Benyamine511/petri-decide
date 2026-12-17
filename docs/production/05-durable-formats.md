# 05 — Durable formats: versions, migrations, checkpoint freshness

Status: **implemented in 0.9.0** (roadmap priorities 1 and
2; ADR [0005](../adr/0005-versioned-durable-formats.md) and
[0009](../adr/0009-checkpoint-freshness-and-terminal-runs.md)). Numbers
below were measured on the box described in [01 §6](01-reconnaissance.md).

## 1. Inventory

| Object | Format (current) | Written by | Read by | Versions read | `format_version` / `writer` |
|---|---|---|---|---|---|
| Checkpoint | `petri-decide/checkpoint@3` | `_run/checkpoints.CheckpointManager.save` | `CheckpointManager.load` | @3, @2 (0.6.0–0.8.1, N−1), @1 (0.5.0, N−2, unsigned, unchanged rules) | mandatory from @3 (signed by the `mac`) |
| Freshness record | `petri-decide/checkpoint-freshness@1` (new) | `CheckpointManager.save` through `SupportsFreshness.save_freshness` | `CheckpointManager._check_freshness` | @1 | mandatory (signed by its `mac`) |
| Idempotency receipt | `petri-decide/receipt@1` | `FileReceiptStore._write` | `FileReceiptStore.get` | @1 | added as optional fields (0.8.1 still reads new receipts, measured) |
| Audit events | `petri-decide/audit@1`, declared in `run_started.extra.format` (+ `writer`) | `_run/emitter.AuditEmitter.emit` | `verify_audit` | @1 (absent = written by 0.8.1 or earlier) | in the signed `run_started` |
| Audit head | `petri-decide/audit-head@1` | `JsonlAuditSink` | `verify_audit` / `JsonlAuditSink` | @1 | added as optional fields |
| Conformal calibration | `petri-decide/conformal@2` | `ConformalCalibration.to_dict` | `from_dict` | @2, @1 | **not added**: the file fingerprint is traced in the provenance and in configurations; adding a field would change it |
| Label bias | `petri-decide/label-bias@1` | `LabelBias.to_dict` | `from_dict` | @1 | not added (same reason) |

Not present in the code base, so not versioned here: external-effect states beyond the
receipt, outbox messages, anchoring exports (roadmap items 6 and 11). They will use the
same helper (`petri_decide.persistence.formats`) when they are written.

## 2. Compatibility policy

Implemented once in `petri_decide/persistence/formats.py` (`FORMATS`, `check_format`):

1. The name `petri-decide/<kind>@<version>` is authoritative. A version changes only for
   a change an older reader must not accept (a new mandatory check or meaning). Additive
   optional fields keep the version; readers ignore unknown fields.
2. From the version that introduces it (`versioned_since`), `format_version` is
   mandatory and must equal the version of the name (otherwise: "inconsistent format").
3. A version newer than the current one is refused with an error naming the writer and
   the action ("written by a newer petri-decide (petri-decide X); ... upgrade"). It is
   never read "as best as possible".
4. A version older than the oldest readable one is refused with "no longer readable".
5. Older versions are migrated **in memory** by explicit functions
   (`_run/checkpoints._migrate`); nothing is rewritten on disk unless the user runs the
   migration (§4). The signature is checked on the original before migration.

## 3. Checkpoint freshness

Details of the original issue are kept for the private channel of `SECURITY.md`.
Mechanism, independent layers:

1. **Generation in the checkpoint.** `checkpoint@3` carries `generation` (1 for the
   first checkpoint, +1 at each save), covered by the `mac`. Older formats count as
   generation 0.
2. **Freshness record in the store** (`SupportsFreshness`, implemented by
   `FileCheckpointStore` as `RUN_ID.freshness` and by `MemoryCheckpointStore`): last
   generation written and `finished`, signed with the checkpoint key (distinct format,
   so a record can never be taken for a checkpoint). At resumption,
   `StaleCheckpointError` (a `CheckpointError`) when: the checkpoint generation is
   lower than the record; the record says finished and the checkpoint does not; a
   `checkpoint@3` has no record; the record is altered, copied from another run, signed
   with another key, or has invalid content. Write order: record 0 **before** the first
   checkpoint (synced), then after each checkpoint the record of its generation.
   Crash analysis:

   | Crash point | State on disk | Resumption |
   |---|---|---|
   | after record 0, before checkpoint 1 | record 0, no checkpoint | "unknown run"; `run()` with the same id works (record overwritten) |
   | after checkpoint g, before record g | checkpoint g, record g−1 | accepted (g ≥ g−1); record g written at the next save |
   | power cut after a non-synced record rename | record g or an earlier one | accepted (a lagging record only weakens the check) |
   | during `delete` (checkpoint removed first) | record without checkpoint | harmless |
   | after `run_finished`, before the final checkpoint | last step checkpoint g, record g | completed from the audit when it is read (no execution, no event); without it the end is played again |

3. **Audit read at resumption and migration** (review rounds). When an audit sink that
   can read back the run is configured (`JsonlAuditSink`, `DbApiAuditSink`, protocol
   `SupportsHistory`), resumption and migration read the run's events
   (`audit/history.py`, events parsed, not verified: an extra event can only refuse,
   except the completion below) and raise `StaleCheckpointError` when the audit already has the run's
   `run_finished` while the checkpoint is not finished, when it has events beyond the
   `seq_reserved` of the checkpoint (a later checkpoint was written), or when a
   `run_resumed` already recorded a generation not lower than the checkpoint's. This
   covers runs written by 0.8.1 (no record yet) and a checkpoint restored together with
   its record. A torn last line (crash while writing) is skipped. When the audit has the
   run's `run_finished` and the checkpoint is the one written just before it, the run
   is completed instead (see §7).
4. **Audit verification.** `verify_audit` now reports as **errors**: any event of a run after
   its `run_finished`; a `run_resumed` whose signed `extra.checkpoint_generation` is
   not newer than the one of an earlier resumption of the same run. It also checks the
   declared audit format of each run.

Tests: `tests/test_checkpoint_freshness.py` (regression test
`test_an_earlier_signed_checkpoint_of_a_finished_run_is_not_resumed`; audit detection
`test_verify_audit_reports_events_after_run_finished_as_an_error`; unfinished-run
rollback on file and memory stores; deleted, altered, foreign, unreadable, future
record; crash between checkpoint and record; purge and delete; fsync pattern; audit
generation rule).

**About the audit `.head` file.** Deleting `audit.jsonl.head` is not part of this
freshness logic: the head protects the audit file against tail truncation (deleted last
runs), not checkpoints. Its absence is still reported by `verify_audit` as a warning
("no head checked"), unchanged, because exported copies are legitimately verified
without it. The record that plays the same role for checkpoints is
`RUN_ID.freshness`, and its deletion **is** refused (test
`test_a_deleted_freshness_record_refuses_the_resumption`).

## 4. Migration of existing 0.8.1 files

- Nothing to do to keep running: 0.8.1 checkpoints, receipts, audits and heads are read
  as they are (fixtures written by 0.8.1 itself in `tests/fixtures/compat_081`,
  generator `generate.py` run with the 0.8.1 sources).
- An **active** 0.8.1 run resumed by the new version is saved as `checkpoint@3` with
  `migrated_from: "petri-decide/checkpoint@2"` and gets its freshness record
  (`test_an_interrupted_0_8_1_run_is_resumed_by_the_current_version`).
- A 0.8.1 run gets its freshness record the first time it is touched (resumed, even if
  finished, or migrated): an earlier copy is refused from then on
  (`test_resuming_a_finished_0_8_1_run_protects_it_from_an_earlier_copy`). Before
  that, an earlier copy is refused when an audit of the run that can be read back is
  configured
  (`test_an_earlier_0_8_1_checkpoint_is_refused_when_its_audit_shows_the_run_finished`);
  without it, only `verify_audit` of the complete audit reports it
  (`test_without_its_audit_an_earlier_0_8_1_checkpoint_is_still_caught_by_verify_audit`).
  The `production-strict` profile resumes only migrated checkpoints. Run once after the
  upgrade, while no run is active:

  ```bash
  petri-decide migrate-checkpoints workflow.yaml --checkpoints ./checkpoints --audit audit.jsonl
  ```

  (Python: `Orchestrator.migrate_checkpoints()` with the audit sink). Each run is claimed
  and goes through every check of a resumption, the audit check included; a checkpoint
  the audit shows to be earlier than its run is left unmigrated and reported
  (`test_migration_refuses_an_earlier_copy_of_a_run_finished_in_the_audit`). Without
  an audit file, migration needs `--allow-unchecked` (warning)
  (`test_migration_of_a_0_8_1_checkpoint_needs_an_audit_or_an_explicit_opt_out`).
  Nothing is executed, no event is emitted
  (`test_an_earlier_0_8_1_checkpoint_is_refused_once_the_store_is_migrated`).

## 5. Rollback (downgrade to 0.8.1) and its limits

Measured with the 0.8.1 sources reading files written by this branch
(`/workspace/petri-prod-work/downgrade_*.py`, outside the repository):

| Object written by this branch | Read by 0.8.1 |
|---|---|
| `checkpoint@3` (active or finished run) | refused: `CheckpointError: unknown checkpoint format` (safe failure, nothing replayed) |
| receipt (`receipt@1` + optional fields) | read (`done`) |
| audit file and head | `verify_audit`: `ok=True` |

Procedure: finish (or abandon) the active runs with the new version before
downgrading. Checkpoints already in `checkpoint@3` cannot be resumed by 0.8.1; there is
no down-migration, on purpose (it would remove the freshness protection). Freshness
records left on disk are ignored by 0.8.1.

## 6. Measured cost

`python benchmarks/persistence_costs.py --runs 200`, reference workflow (6 checkpoint
writes per run), two alternating series per version on the same box
(`bench-final.log`, outside the repository):

| Scenario (concurrency 1 unless stated) | 0.8.1 run/s (p50) | this branch run/s (p50) |
|---|---|---|
| file checkpoints, memory audit | 230.1 (4.21 ms), 224.7 (4.16 ms) | 177.4 (5.44 ms), 171.1 (5.64 ms) |
| + JSONL audit `fsync=per_event` | 177.4 (5.34 ms), 168.5 (5.70 ms) | 133.0 (7.23 ms), 126.5 (7.56 ms) |
| + JSONL audit `fsync=per_run` | 201.6 (4.78 ms), 190.2 (5.10 ms) | 146.3 (6.55 ms), 148.3 (6.60 ms) |
| `fsync=per_event`, concurrency 8 | 188.1, 196.7 | 157.4, 156.7 |

The freshness record costs about **1.3 ms per run** here (about −24 % throughput with
file checkpoints): one synced creation per run and one atomic rename per checkpoint.
Variants measured before this one (record synced at every save, then also at the end
of the run) cost more for no safety gain, since a lagging record is safe. A store that
keeps the record in the same transaction as the checkpoint (database coordinator,
roadmap item 5) removes most of this cost.

## 7. Residual limits

- A **joint** restoration of a checkpoint and its record is refused at resumption when
  an audit sink that can read back the run is configured (`JsonlAuditSink`, or
  `DbApiAuditSink`: `test_a_checkpoint_restored_with_its_record_is_refused_by_the_audit`,
  `test_a_checkpoint_restored_with_its_record_is_refused_by_a_db_api_audit`). It is
  **not** detected when the audit is restored to the same earlier point too, when the
  audit of the run is in a rotated file no longer configured, or when the audit goes
  only to a destination that cannot read it back: the audit is not read then. Decision:
  no protection without a readable audit. The default profile keeps this limit; the
  `production-strict` profile refuses such a destination (check
  `audit_without_history`). External anchoring of the audit (roadmap item 11) and the
  coordinator with fencing (item 5) narrow it.
- A run whose `run_finished` was written but whose final checkpoint was not (crash in
  between) is completed at resumption when its audit is read: the checkpoint written
  just before the event (final marking, next `seq`, same `calls`, event chained on
  its last hash, no later event) gets its final version, nothing is executed nor
  emitted (`test_a_crash_between_run_finished_and_the_final_checkpoint_is_completed_at_resumption`).
  Any earlier checkpoint is still refused. The write order (event, then checkpoint) is
  kept: the reverse would leave, after a crash, a finished checkpoint whose
  `run_finished` is missing from the audit for good. Without a readable audit, the
  resumption of such a run plays the end again (`run_resumed` then a second
  `run_finished`, reported by `verify_audit`): unchanged behavior of 0.8.1.
- An audit that cannot be read at resumption or migration (permissions, invalid UTF-8
  in a line about the run, line longer than `MAX_AUDIT_LINE_BYTES` = 4 MiB that
  mentions the run, database error) raises `AuditUnreadableError` naming the file or
  table and the line, never its content; nothing is resumed or migrated. An oversized
  line that does not mention the run is skipped, read in 64 KiB chunks: it cannot be an
  event of that run. A torn last line (no end of line) is skipped as before.
- **Without audit key, freshness is forgeable**: records and checkpoints are only
  SHA-256 fingerprinted, recomputable by anyone who can write the store (unchanged
  rule, warned at resumption). The `production-strict` profile refuses to start without
  a key (`unsigned_audit`).
- Reading the audit at resumption scans its JSON Lines file (lines of other runs are
  skipped before parsing): its cost grows with the file size; rotate the audit.
- A custom store without `SupportsFreshness` only has the audit-side detection (the
  `production-strict` profile of ADR 0006 refuses it: check
  `checkpoint_store_without_freshness`).
- **Decision (M3):** the Python arguments `profile=` and `strict_exceptions=` take
  precedence over the workflow's `profile` and `strict_exceptions`, so code can
  deliberately relax a strict workflow (the workflow's exceptions are kept only when
  `profile=` names the same profile); no environment variable changes the profile, and
  an unknown profile name is refused (`ConfigError`).
- **Decision (M4):** the `production-strict` profile bounds model responses with
  `max_tokens` (check `unbounded_response`); the HTTP executor (`openai_compat`)
  always bounds the response size with `max_response_bytes` (10 MiB by default),
  which is not a check of the profile. Input size is already bounded elsewhere
  (`max_chars` per decision point, 20 000 characters by default and 2 000 for GLiNER;
  `EGRESS_MAX_CHARS` = 200 000 characters at the egress guard), so the profile adds no
  separate input-size check.
- **Decision (M6):** only the first freshness record of a run is fsynced (when the file
  is created; its folder is synced by the first checkpoint written just after); later
  records are replaced by an atomic rename without fsync, because after a power cut an
  older record only makes the check less strict and never refuses the latest
  checkpoint.
- `writer` shows the package version: on this branch it still reads
  `petri-decide 0.8.1` because the version number is a release decision.
