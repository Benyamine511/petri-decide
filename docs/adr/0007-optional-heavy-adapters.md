# 0007 — PostgreSQL, KMS and WORM as optional, deferred adapters behind light interfaces

## Context

The brief asks for a PostgreSQL reference coordinator, KMS integration and WORM
anchoring. The project is at 0.8.1 (Beta), has a PyYAML-only core (principle 13) and no
known multi-host deployment. Measured single-host throughput with synced files is about
180–220 runs/s for the reference workflow on the measured box.

## Decision

Define the interfaces now (`RunCoordinator`, `EffectStore`, `KeyProvider`,
`AnchorSink`) with memory and local implementations. Ship PostgreSQL
(`[postgres]`, psycopg 3), envelope encryption (`[crypto]`), KMS/vault and WORM object
storage adapters only as optional extras, and only when a named deployment or a
measurement requires them (triggers in `docs/production/04-roadmap.md`). When built, the
PostgreSQL adapter is tested against a real local server, never presented as tested
otherwise.

## Consequences

No heavy dependency or untested adapter in the default install. Users needing multi-host
today must provide a `CheckpointStore` with claims backed by their database (documented
today) until the reference adapter exists.

## Status

Proposed.
