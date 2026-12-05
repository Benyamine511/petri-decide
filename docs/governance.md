# Governance and traceability

## Audit without raw data

Each run produces a sequence of events: `run_started`, `decision`, `execution_started`,
`fired`, `execution_failed`, `human_review`, `hook_failed`, `run_resumed`,
`run_finished`. An event **never** contains the text of a request or the output of a
model: only names, scores, reasons and fingerprints (SHA-256, or HMAC-SHA256 with an
audit key).

| Field | Contents |
|---|---|
| `input_hash` | fingerprint of the original request, repeated in **every** event |
| `content_hash` | fingerprint of what a decision point routed (may differ after a fan-in) |
| `output_hash` | **deterministic** fingerprint of an executor's output (canonical JSON: sorted sets, Pydantic models and dataclasses by their fields); an output without a canonical form (arbitrary object) has no fingerprint: empty `output_hash` and `extra.output_unhashable` = its type |
| `error_type`, `error_hash` | type of the error and fingerprint of its message (never the message) |
| `config_hash` | fingerprint of the configuration (calibrations included) |

With an audit key (see below), these content fingerprints are HMAC-SHA256 (prefix
`hmac-sha256:`): a short request ("Bonjour", a file number) can no longer be recovered by
trying a dictionary of texts. **Without a key (0.6.0), no content fingerprint is
written**: `input_hash` is `"unkeyed"` and `content_hash`, `output_hash`, `error_hash` are
absent. Up to 0.5.0 they were plain SHA-256, and a French mobile number (2·10⁸
candidates) was found back by enumeration in minutes. `Orchestrator` logs a warning and
`verify` reports it when an audit sink is used without key;
`Orchestrator(require_audit_key=True)` (CLI `--require-audit-key`) refuses to start.

## Chained audit and verification

The events of **each run** form a chain, always active, without configuration:

| Field | Contents |
|---|---|
| `seq` | number of the event in the run: 1, 2, 3… (a gap is only possible just before `run_resumed`) |
| `prev_hash` | `hash` of the previous event of the same run (absent for the first) |
| `hash` | fingerprint of the event: SHA-256 (without key) or HMAC-SHA256 (with key) of its canonical JSON representation (`json.dumps(..., sort_keys=True, separators=(",", ":"), ensure_ascii=False)`), `hash` field excluded |

Verification:

```bash
petri-decide audit-verify audit.jsonl          # exit code 0: intact, 1: altered
```

```python
from petri_decide import verify_audit

report = verify_audit("audit.jsonl")  # or a list of events / dicts
print(report.summary())  # report.ok, .errors, .warnings, .runs
```

The first line of the summary distinguishes the **file** from the **verification**:

| Summary | Meaning |
|---|---|
| `INTACT … file signed with HMAC-SHA256, verified with key` | authenticated |
| `INTACT … file chained with SHA-256 without signature, verified without key` | intact, not authenticated (warning) |
| `NOT AUTHENTICATED (key missing) … signatures NOT verified` | signed file, no key given: set `PETRI_AUDIT_KEY` (or `--key-env`); exit code 1 |
| `ALTERED OR INVALID …` | at least one integrity error (details marked `✗`); exit code 1 |

`report.file_mode` (`"hmac-sha256"`, `"sha256"`, `"mixte"` (mixed), `"inconnu"`
(unknown); machine-readable values kept from 0.4) describes the file, `report.keyed` says
whether a key was used to verify, `report.key_missing` flags a signed file verified
without a key. Likewise, `report.runs` maps each `run_id` to `"terminé"` (finished) or
`"incomplet"` (incomplete).

Verification reports the **deletion**, **modification**, **duplication** or
**reordering** of an event, a truncated line, and a **truncated** run (last event other
than `run_finished`; `--allow-incomplete` / `allow_incomplete=True` for a run in progress
or interrupted). Runs can be interleaved in the file (`run_many`). For an SQL audit, pass
the `payload` values sorted by `run_id, seq`:
`verify_audit((json.loads(p) for (p,) in conn.execute("SELECT payload FROM petri_decide_audit ORDER BY run_id, seq")), ordered=False)` (the export is sorted by run, not in emission order: since the second round of 0.6.0 the order of the runs is checked otherwise).

**Resumption.** After a crash, `run_resumed` attaches (`prev_hash`) to the last event
covered by the checkpoint. The events of the interrupted step (emitted after that
checkpoint, then replayed) stay in the file; verification counts them and reports it as
a warning.

### Audit key (recommended in production)

Set the environment variable `PETRI_AUDIT_KEY` (at least 16 random characters, for
example `python -c "import secrets; print(secrets.token_urlsafe(32))"`; since 0.6.0 a key
whose estimated entropy is below 64 bits, such as `"k" * 32`, is refused and `doctor`
warns below 128 bits), in the process
that runs **and** in the one that verifies. Nothing else to change: `Orchestrator`,
`run`, `resume` and `audit-verify` read it automatically. In Python,
`Orchestrator(..., audit_key=...)` or `audit_key_env="OTHER_VARIABLE"` (`None`: never a
key); on the command line, `audit-verify --key-env OTHER_VARIABLE`.

- The key is never written (audit, checkpoint, provenance, messages); only derived
  subkeys are used for the computations. `provenance["audit_chain"]` only gives the
  algorithm (`hmac-sha256` or `sha256`).
- A run must be resumed with the **same** key: otherwise `resume` refuses with an
  explicit message (the chain would become unverifiable).
- With a key, an unsigned event (`sha256:`) is an error: the file cannot be
  "downgraded" by recomputing it without a key.
- **Key rotation (0.6.0).** Each signed event carries `key_id`, a non-secret identifier
  of the key (an HMAC of a constant, from which the key cannot be recovered). To verify
  a file that spans a rotation, give the former keys too: `verify_audit(path,
  keys=[old_key], key=new_key)` or `audit-verify FILE --previous-key-env
  PETRI_AUDIT_KEY_OLD`. Each event is checked with the key it names; an unknown
  `key_id` is an error. Events written by 0.5.0 (without `key_id`) are accepted if one
  of the given keys verifies them. The report lists the `key_ids` seen.

### Limits

- **Without a key**, chaining detects accidents and partial edits, but **not** a person
  able to rewrite the whole file: they can recompute the whole chain. `audit-verify`
  reminds it with a warning. Use a key (kept out of reach of those who can write the
  audit) for a proof of integrity.
- Chaining is per run, and since 0.6.0 also **across runs**: each `run_started` carries
  the orchestrator instance (`extra.instance`, random) and its run counter
  (`extra.instance_seq`, 1, 2, 3…). Deleting a whole run leaves a gap, and a run copied
  into another file arrives with a counter that does not belong there: `audit-verify`
  reports both (with `--allow-incomplete`, a missing beginning, for example after a
  log rotation, is only a warning; verify rotated files together). Still not
  detectable: the **last** runs of an instance cut off from the end of the file (tail
  truncation), and a run whose `run_started` could not be written leaves a gap that is
  reported. Export the head of the chain to a write-once storage if that matters, and
  compare `report.runs` to your source of truth. Audits written before 0.6.0 have no
  counter: deleting a whole run stays undetectable there.
- The end of a step interrupted by a crash (events emitted after the last checkpoint)
  cannot be verified: these events are not part of the path finally followed. Calls made
  by such a step are counted nowhere (see
  [Persistence](persistence.md#semantics)): an `execution_started` without its `fired`
  before `run_resumed` marks them.
- **Permissions** (0.7.0): `JsonlAuditSink` creates the file and its head `0600` and
  tightens an existing file on first write (POSIX); `mode=0o640` gives read access to a
  group, `mode=None` keeps the 0.6 behavior.

### Keeping the head out of reach (write-once storage)

The head detects the runs cut off the end of the file, but a person able to roll back
**both** the file and its head to an earlier state is not detected from them alone
(pinned by a test). To close that gap, copy the head where that person cannot rewrite
it, then verify against the copy:

<!-- doc-test: fragment (context variables: sink, put_object, bucket) -->
```python
import json
import time

head = sink.head  # {"format": ..., "instances": {...}}
# after each batch, or every N minutes: one object per copy, never overwritten
put_object(bucket, f"audit-head/{time.time_ns()}.json", json.dumps(head))
```

```bash
petri-decide audit-verify audit.jsonl --head latest-exported-head.json
```

Suitable destinations: an object store with retention lock (S3 Object Lock in
*compliance* mode, Azure immutable blob storage, GCS bucket lock), an append-only table
that the writer cannot update or delete (database grants), or a WORM log service. The
window of exposure is the time between two copies: what an attacker rolls back within it
is not detected. The key (`PETRI_AUDIT_KEY`) must stay out of reach of whoever can write
the audit, or the whole chain can be recomputed.
- An audit file written by 0.3.0 (without `hash`) is reported as "unchained event".

## Destinations

<!-- doc-test: fragment (context variables: cfg, psycopg, dsn) -->
```python
from petri_decide import DbApiAuditSink, JsonlAuditSink, Orchestrator, OtelObserver

Orchestrator(
    cfg,
    audit=[
        JsonlAuditSink("audit.jsonl"),
        DbApiAuditSink(lambda: psycopg.connect(dsn), paramstyle="format"),
        OtelObserver(),  # one span per event
    ],
)
```

The audit is **fail-closed**: if a destination fails, the run stops. No processing takes
place without a trace: before calling an executor or a reviewer, the orchestrator emits
`execution_started` (transition, `extra.kind`, `extra.budget` for an executor or
`extra.reviewer` for a review); if this event cannot be written, the executor is **not**
called. An `execution_started` without a matching `fired` / `execution_failed` reveals an
interrupted execution (abrupt stop, audit that became unavailable): its side effect may
have happened. An executor not called for lack of budget has no `execution_started`
(only `execution_failed`).

`JsonlAuditSink` is **durable by default**: each `emit` waits until the line is on disk
(`os.fsync`, and the folder when the file is created). For a large volume where losing the
last lines in a power cut is acceptable, `JsonlAuditSink("audit.jsonl", fsync=False)`
only does a `flush` (the line survives a process stop, not a system failure).
`fsync="per_run"` (0.6.0) syncs only at `run_finished` and at `close()`.

Parallel batch (0.6.0): when an execution of a batch fails without `on_failure`, the
other executions of the batch, which really ran, are traced (`fired`) and the failure
is traced (`execution_failed`, `extra.fatal = true`) **before** the run stops with
`RunError`. A human policy that raises (for example `Interactive` on a closed input) is
traced as an `execution_failed` of the review, then the run stops with `RunError`.

`DbApiAuditSink` can be shared by several runs in parallel (`run_many`, fan-out): all
writes go through a dedicated writer thread that owns the single connection. A simple
factory such as `lambda: sqlite3.connect("audit.db")` is enough (no need for
`check_same_thread=False`). `emit` stays synchronous and re-raises the driver error in
the run concerned; a connection that became unusable is reopened at the next event.
`close()` can be called from any thread.

## Provenance

`result.provenance` describes what produced the result: version, configuration
fingerprint, proof done or not, router of each point (type, model), fingerprint of each
conformal calibration, and each executor (type, model, URL; never a secret).

## Human reviews

Each `approve`/`reject` pair designates a `reviewer`. A named reviewer without a policy is
refused at startup. Plug in your approval tool with a Python policy:

<!-- doc-test: fragment (context variables: cfg and your two review policies) -->
```python
from petri_decide import Orchestrator

Orchestrator(cfg, human={"expert": expert_validation_queue, "manager": manager_validation_queue})
```

## For a risk committee

What to present: the `verify` report (proven properties and bounds), the conformal
calibration and its evaluation on a separate set (coverage and human fallback rates), an
audit excerpt and the provenance of a result. These elements help document a system;
they do not replace a legal compliance analysis.
