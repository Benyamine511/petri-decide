# 0002 — Keep synchronous, threaded execution; no asyncio rewrite or microservices without measurement

## Context

The engine is synchronous; executors run in a per-orchestrator thread pool; `run_many`
runs several runs on threads. The brief (principle 12) forbids introducing asyncio or
microservices "by principle". Measurements on 2026-12-16 (one box, reference workflow,
`docs/production/01-reconnaissance.md` §6): 0.56 ms p50 per run without persistence;
4.21 ms with file checkpoints; 5.40 ms with checkpoints and a per-event synced audit;
concurrency 8 raised throughput only from 180.0 to 206.4 run/s because synced writes
dominate. With executors that wait 20 ms, threads already overlap the waits (17.5 →
134.6 run/s from concurrency 1 to 8).

## Decision

Keep the synchronous engine and thread-based executors. Do not add an async API or split
the framework into services in this effort. Reduce durability cost, if needed, by
batching writes in one transaction (database backends), not by changing the concurrency
model. The Pydantic AI executor keeps using asyncio internally per call (exists today).

## Consequences

No API break, no second code path to prove. Threads that cannot be cancelled (deadline on
arbitrary code) must be bounded and reported (roadmap step 9). Revisit only with a
benchmark where threads are the measured limit (memory or scheduling with many
simultaneous waiting calls per worker).

## Status

Proposed.
