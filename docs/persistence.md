# Persistence and resumption

The marking of the net, plus the data of the task, is the **complete** state of a run.
With a checkpoint storage, it is saved after each step (atomic write: never a half-written
file; `FileCheckpointStore` syncs the file then the folder, so a written checkpoint
survives a power cut).

```python
from petri_decide import FileCheckpointStore, Orchestrator

orch = Orchestrator("workflow.yaml", checkpoints=FileCheckpointStore("checkpoints/"))
orch.run("Compare les offres A et B", run_id="case-42")
# ... crash, restart: resume from the last checkpoint (result returned if the run is over)
orch.resume("case-42")
```

On the command line: `petri-decide run ... --checkpoints FOLDER`, then
`petri-decide resume workflow.yaml RUN_ID --checkpoints FOLDER`.

## Semantics

- **At least once**: the step in progress at the time of the crash is replayed. An
  executor with an external side effect (payment, sending) must be idempotent: wrap it
  in `Idempotent`, or pass `task.idempotency_key` to the external API (0.7.0; see
  [Idempotent external effects](idempotency.md)).
- **Calls of an interrupted step** (0.7.0, clarified): `result.calls`, `net.max_calls`
  and the `calls` of the audit count the calls of **completed** steps. A call made by a
  step that the crash interrupted is counted nowhere, and the replayed step calls again:
  a run can make up to `max_calls` of that step more real calls per crash. The audit
  shows it: an `execution_started` with no `fired` for it before `run_resumed`. For
  billing and quotas, the provider's own count is the reference; `Idempotent` avoids the
  second call for effects.
- **Permissions** (0.7.0): the folder is `0700` and checkpoints and lock files `0600`
  (POSIX); an existing folder with broader permissions is tightened on first use.
  `FileCheckpointStore(folder, private=False)` leaves a folder shared with a group as
  it is. On Windows, protect the folder with its ACLs.
- A finished run is never replayed: `resume` returns its result.
- If the configuration (or a calibration) changed since the checkpoint, `resume` refuses;
  `force=True` (`--force`) overrides it knowingly.
- **Audit numbers (`seq`) unique and increasing per run**, even after a resumption. Each
  checkpoint reserves a block of numbers (`seq_reserved`) before the corresponding events
  are emitted; a resumption restarts beyond that reserve. The events emitted after the
  last checkpoint (interrupted step, replayed on resumption) therefore stay in the audit,
  and the resumption never reuses their `seq`: there can be a **gap in the numbers** just
  before `run_resumed`, never a duplicate. The very first checkpoint is written before
  `run_started`: if that save fails, nothing is emitted and the same `run_id` can be
  started again.
- Outputs and `data` must be JSON values, `tuple`, `set`/`frozenset`, dictionaries (any
  keys: `{1: "a"}` comes back as `{1: "a"}`) or Pydantic `BaseModel` objects. The
  encoding is **reversible**: the resumption finds exactly the same types. Otherwise, the
  error happens **at save time**, not at resumption.
- **A checkpoint never imports code.** A Pydantic model is only restored if its class is
  allowed: registered **automatically** are the `output_type` / `output_model` classes of
  the executors, those of the return annotation of your functions
  (`def analyze(t) -> Analysis`, `-> Analysis | None`, `-> list[Analysis]`, including
  `type: python` and callable objects) and those already saved by the same process; for
  another class (for example a model placed in `data` by your code), pass it to
  `Orchestrator(..., checkpoint_models=[MyClass])`. Otherwise, `resume` raises
  `CheckpointError` with this advice, instead of importing the module named by the file.
  0.3.0 checkpoints remain readable (same rules for their models).
- **Signed checkpoints (0.6.0, format `checkpoint@2`).** Each checkpoint carries a `mac`
  over all its fields and a `text_hash` of the text. With an audit key, the `mac` is an
  HMAC with a sub-key derived from it: a checkpoint modified without the key (marking
  moved past a review, text swapped...) is refused at resumption (`CheckpointError`,
  "signature"). Without an audit key the `mac` is a plain SHA-256: it only detects
  corruption and naive edits, anyone with write access to the store can recompute it.
  Protect the store, or configure an audit key. A 0.5.0 checkpoint (`checkpoint@1`, not
  signed) is resumed without audit key, or with `force=True` when a key is configured.
- **Format versions (0.9.0, format `checkpoint@3`).** Each checkpoint also carries
  `format_version`, `writer` (`petri-decide <version>`) and a `generation`: 1 for the
  first checkpoint of a run, increased by one at each save, covered by the `mac`.
  Checkpoints written by 0.6.0 to 0.8.1 (`checkpoint@2`) and by 0.5.0 (`checkpoint@1`,
  same rules as before) are still read and resumed; the next save writes them as
  `checkpoint@3` with `migrated_from`. A checkpoint written by a newer petri-decide is
  refused with an error that names its writer: upgrade where the run is resumed. The
  compatibility policy of every durable format is in
  `petri_decide.persistence.formats`. Downgrading: 0.8.1 refuses a `checkpoint@3`
  ("unknown checkpoint format"), so finish the active runs before going back.
- **Freshness record (0.9.0).** `FileCheckpointStore` and `MemoryCheckpointStore`
  keep, beside each checkpoint, a small record signed like the checkpoints: the last
  generation written and whether the run is finished (`RUN_ID.freshness` for the file
  store). At resumption, a checkpoint older than its record, a checkpoint of a finished
  run that is not the final one, or a `checkpoint@3` whose record is missing raises
  `StaleCheckpointError` (a `CheckpointError`): restore the latest checkpoint, or
  restart the work under a new `run_id`. `delete` and the purge remove the record with
  the checkpoint. The record is written after the checkpoint, so a crash between the two
  still resumes. When an audit sink that can read back a run is configured
  (`JsonlAuditSink`, `DbApiAuditSink`, or a custom sink with a `run_history(run_id)`
  method, protocol `petri_decide.audit.history.SupportsHistory`), resumption also reads
  the run's events and refuses a checkpoint the audit shows to be earlier than the run
  (run already finished, events beyond the checkpoint, or a resumption generation that
  does not advance): this covers a checkpoint restored together with its record, and
  runs written by 0.8.1. A run interrupted between its `run_finished` event and its
  final checkpoint is completed at resumption: the checkpoint written just before the
  event (final marking, next `seq`, chained on it) gets its final version, nothing is
  executed nor emitted. An audit that cannot be read (file not readable, line about the
  run not valid UTF-8, line longer than `audit.history.MAX_AUDIT_LINE_BYTES` = 4 MiB
  that mentions the run, database error) raises `AuditUnreadableError` (a
  `CheckpointError` naming the file or table, never its content): nothing is resumed.
  Limits: an audit restored to the same earlier point, or not readable at resumption
  (rotated file no longer configured, sink without `run_history`), is not checked
  (the `production-strict` profile refuses such a sink: `audit_without_history`); `verify_audit` of the complete audit still reports a run that
  continues after its `run_finished`. Without audit key, records are only
  fingerprinted, hence forgeable by anyone who can write the store. A custom store
  without the record (see below) only has the audit-side checks.
- **Migrating checkpoints (0.9.0).** Checkpoints of 0.8.1 or earlier have no
  generation until they are saved again (a 0.8.1 run gets its freshness record the
  first time it is resumed, even finished). `Orchestrator.migrate_checkpoints()` (CLI:
  `petri-decide migrate-checkpoints CONFIG --checkpoints D --audit FILE`) rewrites them
  in the current format after every check of a resumption (audit key, signature,
  configuration, audit), without executing anything nor emitting an event; a
  checkpoint the audit shows to be earlier than its run is left unmigrated and
  reported. A readable audit of the run (file, or a `DbApiAuditSink` holding its
  events) is required (`allow_unchecked=True`, CLI `--allow-unchecked`,
  migrates without it, with a warning). The `production-strict` profile resumes only
  migrated checkpoints.

## Only one execution at a time per `run_id`

`run` and `resume` **reserve** the `run_id` before any processing and release it at the
end (success or error). A second simultaneous start of the same run (another thread,
`run_many` with a duplicate, another process on the same checkpoint folder) fails at once
with `RunLockedError` (a subclass of `CheckpointError`), **without executing anything**,
with a message that says what to do (wait, or `resume` if the other execution was
interrupted). Nothing to configure.

- `FileCheckpointStore`: a system file lock on `<run_id>.lock` (the file gives the
  process, the host and the time, for diagnosis). The system releases the lock if the
  process dies, even abruptly: a `.lock` left after a crash does not block the
  resumption, no manual intervention is needed. The lock is held by the
  `FileCheckpointStore` object: keep it alive during the run (which is the case when it
  is passed to `Orchestrator`). On a network folder, exclusivity depends on the file
  system's lock support (NFSv4: yes; some SMB mounts: no).
- `MemoryCheckpointStore`, and the orchestrator without storage: exclusivity within the
  process.

## Run coordinator: leases and fencing (ADR 0003)

The lock above is held as long as the process lives. It never expires, so a hung worker
keeps its run forever, and it does not fence writes: a custom store may not lock at
all. A **run coordinator** adds three things. It is optional, single-host, and used
when it is passed to the orchestrator:

QQQpython
import tempfile
from pathlib import Path

from petri_decide import FileCheckpointStore, FileRunCoordinator, Orchestrator, example_config

folder = Path(tempfile.mkdtemp())
with Orchestrator(
    example_config(),
    checkpoints=FileCheckpointStore(folder / "checkpoints"),
    coordinator=FileRunCoordinator(folder / "leases"),  # processes of one host, local disk
    lease_ttl=30,  # seconds; renewed every third of it
) as orch:
    result = orch.run("Résume ce paragraphe.", run_id="invoice-42")
QQQ

- **Lease with a TTL.** `run` and `resume` acquire a lease on the `run_id`, renew it in
  the background every third of `lease_ttl`, and release it at the end. A worker that
  crashed is taken over once its lease has expired (`RunLockedError` before that).
- **Fencing token.** Each lease carries a token that increases strictly per run, also
  across restarts (`<run_id>.fence`, synced before the lease is returned). A worker whose
  lease expired and was taken over holds an older token. Its next checkpoint, freshness
  record or idempotency receipt is refused with `FencedOffError` before anything is
  written. The check and the write happen under the same OS lock of the run, so the
  refusal does not depend on clocks.
- **Conditional write on the generation.** A checkpoint whose generation is not newer
  than the last one written for the run is refused (`FencedOffError`). Generation 1, a
  new run under the same `run_id`, starts over.

**When the lease is lost** (renewal refused or failed, or the worker's own deadline
passed after a pause), the worker raises `LeaseLostError` before its next audit event,
executor or reviewer call, or durable write, and executes nothing more. It checks
before each step, each execution and each event, and renews once half of the lease has
elapsed. An external call already in progress cannot be recalled. Its receipt
(`Idempotent`) is fenced too, and the effect lifecycle of roadmap item 6 will cover
reconciliation. `LeaseLostError` and `FencedOffError` are `CheckpointError`s. Their
messages name the run, the tokens and the generations, never any content.

**Clocks.** The coordinator dates leases with the wall clock (`time.time`), which all
the processes of one host share. A jump forward ends leases early: the holder is then
fenced off, never corrupted. A jump backward makes a crashed holder's lease last longer
before a takeover. Each worker measures its own deadline with a monotonic clock started
before each acquire or renewal, so it stops before the coordinator considers its lease
expired. Safety, meaning that no stale write is accepted, never depends on a clock.
Only the moment of a takeover does.

**Limits.** `FileRunCoordinator` is for the processes of **one host** on a local disk.
It is not a distributed lock: OS locks on network file systems are not reliable. A
PostgreSQL coordinator for several hosts is deferred (roadmap D1). The store's purge
does not see leases. The default retention purges only finished runs, whose checkpoint
is no longer written, and `finished_only=False` should not run while runs are active.
Without a coordinator, nothing changes from 0.8.1: the run lock above, with the same
errors and messages, is used internally as a coordinator that never expires
(`StoreClaimCoordinator`). The `production-strict` profile requires a coordinator
whenever a checkpoint store is configured (check `checkpoints_without_coordinator`).

**Cost**, measured on the reference box with `benchmarks/persistence_costs.py` and
`benchmarks/coordinator_backends.py` (3 runs each, file checkpoints, memory audit):
about +1.6 ms per run at p50 (5.5–5.8 ms → 7.1–7.3 ms), and a throughput of 131–133
run/s instead of 169–172 run/s sequentially, and 131–137 instead of 191–198 run/s with
`run_many(concurrency=8)`. Per operation (p50): acquire + release 0.54–0.59 ms (two
`fsync`s), renewal 0.08 ms, fenced write 0.08 ms, plus 0.13 ms per checkpoint (0.40–0.43
ms fenced instead of 0.27–0.30 ms). See ADR 0003 for the comparison with SQLite.

A custom coordinator implements `persistence.RunCoordinator` (`acquire`, `renew`,
`release`, `fenced`) and checks itself with `RunCoordinatorContract`
([Conformance kit](conformance.md)).

## Retention: purging finished checkpoints

A checkpoint contains the text of the request, the data and the outputs **in clear
text**. Once the run is finished, it only serves to replay `resume` (which returns the
result without re-executing anything): delete them regularly.

```python
from datetime import timedelta

from petri_decide import FileCheckpointStore

store = FileCheckpointStore("checkpoints/")
store.purge(timedelta(days=30))  # finished runs, saved more than 30 days ago
store.purge(0, finished_only=False)  # everything, including interrupted runs
```

```bash
petri-decide purge checkpoints/ --older-than 30d   # for example in a daily cron job
```

Or, without cron, let the orchestrator purge by itself (`retention` option, disabled by
default):

<!-- doc-test: fragment (context variables: cfg, store) -->
```python
from petri_decide import Orchestrator

Orchestrator(cfg, checkpoints=store, retention="30d")  # or 3600 (seconds), timedelta(...)
```

```bash
petri-decide run workflow.yaml requests.jsonl --checkpoints checkpoints/ --retention 30d
```

After each `run`/`resume` (at most once a minute), the checkpoints of **finished** runs
older than the duration are deleted; a run in progress or interrupted is never touched. A
purge that fails (disk, permissions) never makes the run fail: it emits a
`RuntimeWarning`. `retention` without a storage able to purge (`SupportsPurge`) raises
`ConfigError` at construction.

Since 0.6.0 the raw data of a finished run are **not kept by default**
(`keep_finished_data=False`, SecOps F5); to keep them (replay, debugging), opt in
explicitly (CLI: `--keep-finished-data`):

<!-- doc-test: fragment (context variables: cfg, store) -->
```python
from petri_decide import Orchestrator

Orchestrator(cfg, checkpoints=store, keep_finished_data=True)
```

By default, the last checkpoint of a finished run only keeps the path, the decisions (without
content: fingerprints only), the counters and the final state (`"redacted": true`);
`resume` of such a run returns this result, without text, `data`, outputs or error
messages. The result returned by `run` stays complete. An interrupted run keeps
everything needed to be resumed.

The age is that of the last save. A run being executed (reserved) is never deleted.
Interrupted runs are only deleted on request (`finished_only=False`, `--all`): they could
no longer be resumed. For a custom storage, the optional `SupportsPurge` interface
describes the `purge` method.

## Windows

File storage works on Windows with the same exclusivity guarantees: the lock goes
through `msvcrt.locking` (on a byte located far from the content, so that the holder
stays readable in the `RunLockedError` message) instead of `fcntl.flock`, and the system
releases it when the process closes or dies. Differences:

- `fsync` of a folder does not exist on Windows: after a power cut, the last rename can
  be lost (the file itself is synced);
- `os.replace` fails there if the target is opened by another program (antivirus,
  indexing): the write is retried 5 times (50 ms to 800 ms) before the error;
- the `0600` permissions of the checkpoints (POSIX) have no equivalent: protect the
  folder with its ACLs;
- `run_id` refuses everywhere the names reserved by Windows (`CON`, `NUL`, `COM1`…).
- `JsonlAuditSink` closes its file after each event (0.6.1), since Windows refuses to
  move an open file: log rotation (moving the file away) works as on POSIX.

## Custom storage

Any object that implements `save`, `load`, `delete` and `list_runs`
(`petri_decide.persistence.CheckpointStore`) will do: Redis, SQL database, object
storage.

For exclusivity between machines, add `claim(run_id)` and `release(run_id)`
(`petri_decide.persistence.SupportsClaims`): `claim` raises `RunLockedError` if the run is
taken, and must take over a reservation whose holder has disappeared (for example a
renewed Redis `SET NX PX` lease, or a PostgreSQL session advisory lock). Without these
methods, exclusivity is only guaranteed within the process.

To refuse an earlier copy of a checkpoint at resumption, also implement
`save_freshness(run_id, record)` and `load_freshness(run_id)`
(`petri_decide.persistence.SupportsFreshness`): keep the last record per run, return
`None` when there is none, and delete it with the run. Write it in the same storage as
the checkpoints if you can, ideally in the same transaction.
