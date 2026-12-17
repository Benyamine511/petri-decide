# 0001 — Record architecture decisions

## Context

The production-hardening effort (steps 3 to 14 of the plan in
`docs/production/04-roadmap.md`) changes storage contracts, durable formats and
security policies. Principle 11 of the brief requires an ADR, a migration strategy and
compatibility tests before any public API changes.

## Decision

Keep short decision records in `docs/adr/`, numbered `NNNN-title.md`, with Context,
Decision, Consequences and Status (Proposed, Accepted, Superseded by NNNN, Rejected).
The owner accepts or rejects proposed records.

## Consequences

Every significant change links to its record; reviews check that code matches the
accepted decision.

## Status

Accepted (process decision; content records start as Proposed).
