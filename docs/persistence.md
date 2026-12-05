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
