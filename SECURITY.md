# Security policy

petri-decide supervises agents that handle real requests: a flaw that bypasses a
documented guarantee is treated as a priority.

## Reporting a vulnerability

**Do not open a public issue.** Write to
**[bmazouni@bigapps.fr](mailto:bmazouni@bigapps.fr)** with:

- the version (`petri-decide --version`) and the output of `petri-decide doctor` (it
  never contains the value of a key);
- a minimal configuration and the steps that reproduce the problem;
- what you observed, what you expected, and the impact as you see it.

Do not send keys, real personal data or production audit files.

## Supported versions

Fixes are made on the latest published version (currently the 0.5 series). A release
that fixes a vulnerability says so in the [CHANGELOG](CHANGELOG.md).

## What is a vulnerability

Any bypass of a guarantee described in the documentation, for example:

- a run that reaches a state that `verify` declared impossible, or exceeds a proven
  bound (`max_fires`, `max_calls`, budgets) ([Verification](docs/verification.md));
- a label forbidden by an active constraint that still comes out of the decision gate
  ([Routing](docs/routing.md#the-decision-gate));
- the text of a request, a model output or the value of a key that appears in the
  audit, an error message, the output of `doctor` or of the CLI
  ([Governance](docs/governance.md));
- a tampering with a **signed** audit (`PETRI_AUDIT_KEY`) that `audit-verify` does not
  detect;
- a `run_id` or a configuration path that allows writing outside the intended folder
  ([Persistence](docs/persistence.md));
- a module imported although it is not declared in the configuration.

## What is not (documented limits)

- **A configuration is code**: `callable`, `class`, `output_type`, hooks and the
  `gliner_onnx.py` of an ONNX export are executed at load time. Only load trusted
  configurations and exports ([Configuration](docs/configuration.md#executors)).
- **Checkpoints** contain the request, the data and the outputs **in clear text**:
  protect their folder and purge them
  ([Persistence](docs/persistence.md#retention-purging-finished-checkpoints)).
- An **unsigned** audit is chained (SHA-256) but can be entirely recomputed by someone
  who rewrites the whole file ([Production](docs/production.md#signed-audit)).
- The built-in `pii` detector is a safety net: it sees neither names nor addresses
  ([Routing](docs/routing.md#the-built-in-pii-detector)); the `gliner-entities` detector
  improves recall but does not guarantee it.
- Routing accuracy and the quality of a model's answers are **measured**; they are not
  guaranteed.
