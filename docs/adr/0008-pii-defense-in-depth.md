# 0008 — Data protection that does not depend on detection alone

## Context

Protection of personal data today is detector-based: rules with checksums always on,
optional ML detectors (`token-pii`, `gliner-entities`), fail-closed egress and output
guards. A value the detectors do not recognize can leave. The brief (principles 4 and 6)
forbids relying on the decision model alone and claiming 100 % detection.

## Decision

Add explicit classification (`Sensitive[T]`, levels public / internal / personal /
sensitive / secret) and per-destination policies (block, redact, pseudonymize, review),
applied before detectors and regardless of them; make the detector-failure policy
configurable per destination, default fail-closed. Keep detectors as the second layer for
free text and the guards as the last check. Policies come only from configuration and
code, never from content, so prompt injection cannot change them.

## Consequences

Integrators who classify their fields get protection independent of detection quality.
Unclassified free text keeps today's (measured, not proven) detection. Canary tests must
cover every storage and log location.

## Status

Proposed.
