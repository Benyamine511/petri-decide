# 0006 — A single opt-in `production-strict` profile

## Context

Strictness is spread over several switches: `require_verified` (default on),
`require_audit_key`, `PETRI_DECIDE_STRICT_SUPPLY_CHAIN`, the CLI refusal of
`approve_all` without `--allow-approve-all`, warnings from `verify` and `doctor`.

## Decision

Add `profile="production-strict"` (Python and YAML) that turns the checks listed in the
brief (step 6) into startup errors with precise, actionable messages, each overridable
only by an explicit, named exception recorded in the audit provenance. `doctor` reports
the same checks. The default profile is unchanged.

## Consequences

No behavior change for existing users; one switch for production. Each refusal needs a
test and a documented exception name.

## Status

Accepted; implemented in 0.9.0:
`petri_decide.profiles`, `config.profile` (keys `profile` and `strict_exceptions`),
`StrictProfileError`, `doctor --profile`. 16 named checks, including the refusal of a
checkpoint store without freshness records (ADR 0009, item 3). The exceptions used are
recorded in the provenance and in the `run_started` audit event.
