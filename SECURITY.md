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
- The built-in `pii` detector is a safety net, not a guarantee: see
  [Semantic limits of the PII detectors](#semantic-limits-of-the-pii-detectors).
- Routing accuracy and the quality of a model's answers are **measured**; they are not
  guaranteed.

## Semantic limits of the PII detectors

The egress guard (0.5.1) only blocks what a detector flags. What the detectors cannot
see reaches the model, and is **not** treated as a vulnerability:

- **The `pii` detector reads formats, not meaning.** Since 0.5.1 it normalizes its input
  before matching (Unicode NFKC, invisible characters, non-ASCII digits, HTML and URL
  encoding, base64 chunks, separators and connector words between digit groups, French
  numbers written in words), and recognizes street addresses and dates of birth
  introduced by a keyword (`né le`, `date de naissance`, `DOB`, `born on`). It still
  does not see: **names** alone, cities alone, a date of birth without such a keyword,
  numbers written in words in another language than French, identifiers without a
  checksum or a fixed format (driving licence, passport, tax numbers), an IBAN, a NIR or a
  card with a wrong check digit, and anything split, reworded or encoded in a way that
  needs understanding the sentence (a phone number given as a riddle, digits spread
  over several messages, an encoding other than base64/URL/HTML, a translation).
- **Measured** with 0.5.1 (`detect_pii`, no model): the 33 variants of the 0.5.0 security
  audit (23 obfuscations that reached the LLM with 0.5.0, 10 controls) are all flagged,
  0 reaches the LLM; 0 false alarm on 891 texts without personal data (314 of the
  labeled PII corpus, 538 routing requests, 39 tricky benign texts with numbers, dates,
  versions and references). On the 360 texts with personal data of the labeled corpus,
  recall is **183/360 (50.8 %)**, 158/360 with 0.5.0: every e-mail, IBAN, NIR and French
  phone number is found, but **0 of the 104 texts whose only personal data is a name**,
  and only part of the driving licence (10/25), tax (4/17) and card numbers that fail
  their checksum (9/24).
- **`gliner-entities`** (GLiNER2 named entities, PyTorch) adds names and free-form
  addresses; combined with the `pii` rules it reached 86.0 % recall for 2.3 % false
  alarms in the GLiNER study (French, 300 texts with personal data and 300 without,
  measured before 0.5.1 and not re-measured), so it still misses some. It is a
  statistical model: its result can change with the wording, the language or the model
  revision (pin it with `revision:`).
- **Recommendation**: for data that must never leave, combine `pii` with
  `gliner-entities` or your own NER detector (Presidio...), keep the egress guard on,
  send personal-data routes to a human or a local executor, and measure recall on your
  own traffic. Routing accuracy and detection recall are measured, never guaranteed.
