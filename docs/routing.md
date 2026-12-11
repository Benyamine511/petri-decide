# Routing

## The decision gate

A router decides nothing: it returns one probability per label. The gate then applies, to
**any** router:

1. **validation**: empty, non-text, too long input, control characters → `error`
   transition (the router is not even called);
2. **detectors** → flags, for example `pii`;
3. **contract** of the router: every label present, finite probabilities in [0, 1],
   sum ≤ 1, otherwise `ContractViolation`;
4. **constraints**: the probability of the forbidden labels is removed (or transferred to
   `redirect`) **before** the choice, see [Constraints](#constraints);
5. **selection** among the labels that are not forbidden: conformal prediction if
   `conformal` is configured (forbidden labels are removed from the predicted set),
   otherwise `tau` (the label's own if it has one). Below it → `fallback`; a zero
   probability never routes automatically, even with `tau: 0`;
6. **final safeguard**: a decision that would still designate a forbidden label goes to
   the `fallback` (reason `…+forbidden_label`). A forbidden label can therefore never come
   out.

`petri-decide try workflow.yaml "text"` shows the decision and the probabilities.

## Constraints

```yaml
detectors: [pii, secret]   # "secret": custom detector (see below)
constraints:
  - {when: pii, forbid: [complexe], redirect: humain}   # no LLM on personal data
  - {when: secret, forbid: [simple, complexe]}           # mass removed: likely fallback
```

### Custom detectors

A detector is a `text -> bool` function. Two ways to plug it in:

- in Python: `Orchestrator(config, detectors={"secret": f})` (takes precedence);
- in the configuration (hence also for the CLI: `verify`, `try`, `run`, `calibrate`,
  `doctor`), **root** key `detectors`:

```yaml
detectors:
  pii_gliner: {class: "my_detectors:GlinerPii", options: {threshold: 0.4}}
  secret:     {callable: "my_detectors:contains_a_secret"}
routing:
  detectors: [pii, pii_gliner, secret]
```

`class` is called once at load time with `options` (keyword arguments) and the instance
serves as the detector; `callable` designates the function directly. The module is looked
up first in the folder of the configuration (during the import only), as for `python`
executors and hooks. Safeguards: only **declared** code is imported; a module of the
standard library is refused (`os:system` would receive the text of the request); a
detector declared but used by no point, or an unknown key, is refused at load time;
`petri-decide doctor` lists the custom code loaded. A configuration that declares code is
still executed code: only use trusted files.

A custom **router** is declared the same way in the decision point:
`router: {type: python, class: "my_routers:MyRouter", options: {...}}`; the instance must
have a `probabilities(text, labels, instruction)` method.

### The built-in `pii` detector

It spots, with regular expressions **and checksums** (to limit false positives):

| Data | Recognized forms |
|---|---|
| e-mail | `jean@exemple.fr`, masked: `jean (at) exemple.fr`, `jean[at]exemple[dot]fr`, `jean arobase exemple point fr`, `jean at-sign exemple.fr`; with the bare words `at` and `chez` (0.6.1), only with evidence that an address is meant: an address-like local part with `.`, `_` or a digit (`jean.dupont chez exemple point bzh`, `jdupont75 at gmail.com`), a domain whose dots are written out with a common top-level domain (`jean at exemple dot com`, `jean chez exemple point fr`; not `point bzh`), or an e-mail word (`mail`, `e-mail`, `courriel`) in the 40 characters before (`mail : jean at exemple.fr`); `the price at amazon.fr`, `les prix chez darty.com` and `at a point of sale` are not addresses, `jean ⓐ exemple.fr`, `jean @ exemple . fr` (round 3b); an SSH/SCP remote `user@host:path` (any user) is not an e-mail when it has a technical cue: a repository path ending in `.git`, or one of the commands `ssh`, `scp`, `sftp`, `rsync`, `git`, `hg`, `svn` earlier on the same line; a login right after `ssh`/`sftp` (`ssh -p 2200 user@host`) is not one either; without a cue, `jean.dupont@exemple.fr:/contact` is an e-mail |
| phone | `06 12 34 56 78` with one consistent separator (space, `.`, `-`), `0612345678`, `+33 (0)6…`, `0033 6…`, international `+44 20 7946 0958`, `0044 …`; digit groups separated by anything (`06|12|34|56|78`, `06 12 34 suivi de 56 78`), written in words (`zéro six douze…`, `zero six one two…`) or mixed, as long as the groups are regular and start with 0 or +33; without the 0 (round 3b): a mobile `6 47 20 93 18` (1-2-2-2-2, one separator, not an arithmetic progression) or nine digits right after a phone word (`tél. 612345678`, a `tel` key of the data, also an integer or a float) |
| IBAN | upper or lower case, grouped or not, **mod 97 key checked** (country length checked) |
| NIR (French social security number) | 15 digits grouped or not, Corsica `2A`/`2B`, key introduced by `clé`/`key` or not, **key checked** |
| bank card | 13 to 19 digits, grouped by any separator, **Luhn checked** (a grouped SIRET `3-3-3-5` and a 13-digit number passing the EAN-13 barcode check are ignored) |
| street address (0.6.0) | a number, a street type and a name: `12 rue de la Paix`, `12 r. de la Paix`, `3 bis avenue Foch`, `5 place Bellecour`, `10 Downing Street` |
| date of birth (0.6.0) | a date introduced by `né le`, `née le`, `date de naissance`, `DOB`, `date of birth` or `born on`, numeric or with the month in letters (`née le 3 avril 1985`) |

**Normalization (0.6.0, second round).** The rules run on the raw text **and** on
normalized variants, so that a copy-paste or a disguise does not hide a format the
detector covers: Unicode NFKC (full-width characters), every invisible format character
removed (category Cf: zero-width spaces, soft hyphens, bidi marks, tag characters; and
variation selectors), non-ASCII and circled digits turned into ASCII, the letter O
inside digit groups read as 0, `@` lookalikes, HTML entities (`&#64;`), URL encoding
(`%40`), `\uXXXX`, `\xXX` and quoted-printable escapes decoded, characters spaced out
or joined by separators (`j.e.a.n`, `0-6-1-2`) put back together, French and English
numbers written in words (with `cent`/`mille`, `hundred`/`thousand`), HTML tags and
comments removed, CSS escapes (`\40`) decoded, punctuation lookalikes (`;` Greek
question mark, ideographic full stop...) read as dots, and base64 chunks (decoded up to
twice). The rules stay linear (time proportional to the length): on 40,000-character
adversarial inputs, 0.25 s at worst measured on a lightly loaded machine (Python 3.13,
installed wheel, round 3b of 0.6.0; 0.23 s before round 3b), more under load (0.31 s
measured by the code review on the third round).

**False alarms (second round).** A date with a time (`12/03/2025 14:30`), a list of
numbers (`articles 3, 7, 12 et 15`), a version, an amount or a reference no longer
looks like a phone number: recombined groups must form a phone number with a regular
grouping or a card passing Luhn. A street needs a number, a street type and a name
(`5 place` alone is not an address). Technical e-mail addresses (`support@…`,
`noreply@…`) **are** flagged: they are e-mail addresses.

**Text written by agents (0.6.1).** A calendar date (`2024-05-16`, `16/05/2024`,
`16.05.2024`), with or without its time (`22:55:09`, fraction, `Z` or offset), that no
other digit group touches is a timestamp: it is set aside before the rules and the
decodings, so a log line `[2024-05-16 22:55:09] INFO …` no longer holds a phone number
(`05 16 22 55 09`). A date after a birth keyword stays a date of birth, and a date next to
other digit groups (`2024-06-12 34:56:78`, `06 12 34 56 78 2024-05-16`) is still read by
the rules. Measured on generated corpora (Faker, 1,000 texts each): false alarms on web
requests naming a site (`… at amazon.fr`, `chez darty.com`) 71.8 % → 0 %, on tool log
lines 41.3 % → 0 %, on French business texts with numbers 7.0 % → 0.3 %; recall
unchanged on 3,600 French personal data (e-mail, phone, IBAN, NIR, card, address, date of
birth).

**Limits**: it sees neither names, nor cities alone, nor an address without a number,
nor a date of birth without one of the keywords above, nor IP addresses, licence
plates, passports, driving licences, tax numbers and other identifiers without checksum
or fixed format; an IBAN, a NIR or a card with a wrong key (typo) is not spotted, nor a
value encoded in base32 or ROT13, reversed, or reworded in a way that needs understanding
the sentence. Hexadecimal text is decoded since 0.8.0 (control bytes, separators, `0x`
per byte, UTF-16, hex of hex included), within the limits listed in
[SECURITY.md](../SECURITY.md#hexadecimal-text-080). It is a safety net, not a guarantee (see
[SECURITY.md](../SECURITY.md#semantic-limits-of-the-pii-detectors)).

Measured with the second round of 0.6.0: the 33 variants of the 0.5.0 security audit
are all spotted; of the 40 variants of the counter-audit of the first round of 0.6.0, 30 are spotted (the 22
in a declared format all are) and 10 are not (the limits above); 0/265 false alarms on
the counter-audit's benign corpus (41/265 before) and 0 on the author's 891 texts
without personal data; 185/360 texts with personal data of the labeled corpus (183/360
before, 158/360 with 0.5.0), none of the 104 whose only personal data is a name. In the GLiNER study (300 texts with personal
data and 300 without, measured with the rules of 0.5.0): **52.7 % recall for 0 % false
alarms**; all the injected e-mails, IBANs, NIRs and phone numbers were spotted, none of
the 44 names nor of the 18 addresses. Combined with GLiNER2 entity extraction (PyTorch,
threshold 0.1, "personne" of at least two words), recall goes up to 86.0 % for 2.3 % false
alarms. In production, plug in a real detector (Presidio, NER model…) with
`Orchestrator(detectors={"pii": my_detector})` or by declaring it under another name in
the `detectors` key. `class` accepts any function that **builds** the detector (called
once with `options`):

```yaml
detectors:
  pii_ner: {class: "my_ner:make_pii_detector", options: {threshold: 0.1}}
routing:
  detectors: [pii, pii_ner]
  constraints:
    - {when: pii, forbid: [complexe], redirect: humain}
    - {when: pii_ner, forbid: [complexe], redirect: humain}
```

GLiNER2 NER only exists with PyTorch (the extraction heads are not in the ONNX export). A
binary label "contains personal data" classified by the router separates poorly (95 %
recall for 26 % false alarms): do not use it alone.

A constraint is **active** when its flag (`when`) is raised. All active constraints are
applied **together**, their order has no effect:

1. the **union** of the labels forbidden by the active constraints is computed and their
   probability is set to zero;
2. the original mass of each forbidden label is transferred **only once**, to the
   `redirect` of the first active constraint that forbids it, and **only if that
   `redirect` is not itself forbidden**; otherwise (or without `redirect`) it is removed,
   which pushes towards the fallback;
3. selection only considers the labels that are not forbidden; if all of them are →
   `fallback` (reason `all_forbidden`).

**Validation at load time.** A `redirect` may not target any label forbidden by a
constraint of the same point, itself included, **whatever its flag**: detectors are
arbitrary functions of the text and two different flags can be raised on the same text
(an e-mail address and a secret, for example). Such a configuration raises `ConfigError`.
If you need to forbid the target label in another case, remove the `redirect` (the mass
is then removed and the request probably goes to the fallback). A point built directly in
Python is not validated this way, but the gate stays safe (steps 1 to 3 and the final
safeguard).

### The built-in `gliner-entities` detector (0.5.0)

The `pii` detector sees no names (0/44 injected names in the GLiNER study; 0/18
addresses with the rules of 0.5.0, which did not recognize street addresses). `gliner-entities` keeps the `pii` rules and adds a
GLiNER2 entity extraction pass (PyTorch, extra `gliner`), declared without any code:

```yaml
detectors:
  pii_ner: {type: gliner-entities}           # measured defaults
routing:
  detectors: [pii, pii_ner]
  constraints:
    - {when: pii_ner, forbid: [simple, complexe], redirect: humain}
```

A text is flagged when the `pii` rules match (then the model is not called) **or** when
GLiNER2 finds an entity of one of the types with a confidence ≥ `threshold`; an entity of
the `person_label` type needs at least `min_person_words` words.

| Option | Default | Meaning |
|---|---|---|
| `model` | `fastino/GLiNER2.5-multi-Decide` | GLiNER2 model (Hugging Face repository or local path) |
| `revision` | none | Hugging Face revision; a 40-character commit pins the weights (0.6.0, see [Supply chain](#supply-chain-pinning-models-and-exports)) |
| `threshold` | `0.1` | minimum entity confidence, in ]0, 1] |
| `min_person_words` | `2` | words required for a person (single first names, artists and wake words were the main false alarms) |
| `entities` | 8 French types | `{type: description}` sent to GLiNER2: personne, email, telephone, adresse, iban, numero_securite_sociale, carte_bancaire, numero_identite |
| `person_label` | `personne` | type filtered by `min_person_words` (`null`: no filter) |
| `backend` | `torch` | `onnx` is **refused at load time**: the GLiNER2 ONNX export has no entity (span) head |
| `device`, `threads` | `cpu`, unchanged | PyTorch device and threads (`torch.set_num_threads`, process-wide) |

Measured with the defaults in the GLiNER study (French; 300 texts with personal data,
300 MASSIVE sentences without): recall 258/300 (86.0 %) for 7/300 (2.3 %) false alarms,
against 52.7 % recall and 0 false alarm for the `pii` rules alone; with `threshold: 0.2`,
74.7 % for 1.0 %. Single first names are mostly missed on purpose (14/60 detected with
`min_person_words: 2`). Cost: the model is loaded on first use (about 1.8 GB, 12 s on our
machine) and an extraction took 190 to 940 ms on a CPU; texts matched by the rules cost
no model pass. The options are checked when the configuration loads; the model is loaded
by the first detection, `petri-decide verify` (control examples) or
`petri-decide doctor --load-models`. If the model fails during a run, the decision goes
to the fallback with the reason `router_error` (fail-closed).

Declared under the name `pii`, it **replaces** the built-in detector, which is safe: it
is strictly stronger (the rules always run first):

```yaml
detectors:
  pii: {type: gliner-entities, options: {threshold: 0.15}}
```

### The built-in `token-pii` detector (0.7.0)

A token-classification PII model (one label per token, no span head), read in-process:
by default [`Wismut/nym-pii-multilingual`](https://huggingface.co/Wismut/nym-pii-multilingual)
(MIT, mmBERT-base), its **int8 ONNX** export run by onnxruntime (no PyTorch), pinned to a
commit and to the sha256 of its files. It keeps the `pii` rules and adds the model, like
`gliner-entities`, and protects the gate and the egress guard the same way:

```bash
pip install "petri-decide[token-pii]"         # onnxruntime, tokenizers, numpy, huggingface_hub
pip install "petri-decide[token-pii-torch]"   # backend: transformers (PyTorch)
```

```yaml
detectors:
  pii_tok: {type: token-pii}                   # measured defaults, pinned model
routing:
  detectors: [pii, pii_tok]
  constraints:
    - {when: pii_tok, forbid: [simple, complexe], redirect: humain}
```

A text is flagged when the `pii` rules match (then the model is not called) **or** when
the model finds an entity whose category is listed in `flag`, with a score ≥ `threshold`;
person entities need at least `min_person_words` words **in total** (the model tags first
and last names separately). The model reads `normalize_for_detection(text)`; a text longer
than 2,000 characters is read in overlapping windows (200 characters), never truncated.

| Option | Default | Meaning |
|---|---|---|
| `model` | `Wismut/nym-pii-multilingual` | Hugging Face repository or local directory. Since 0.8.1 (contract S8-2, as `strands-decider`): a relative path is resolved from the configuration folder, never from the current directory, so `./org/model` in the cwd never shadows the Hub repository `org/model`; a path written `./`, `../`, `~` or absolute that is not a directory raises `ConfigError` (no Hub fallback) |
| `revision` | `0ed0242d67a30ca6a83e5f118506ff1e1daf83ca` (default model) | 40-character commit; without it, `SupplyChainWarning` (`ConfigError` in strict mode) |
| `backend` | `onnx` | `onnx` (int8, extra `token-pii`) or `transformers` (safetensors only, no remote code, extra `token-pii-torch`) |
| `subfolder`, `model_file` | `int8`, `model_int8.onnx` (onnx) | where the ONNX file is in the repository |
| `sha256` | the default model's files | `{file: digest}` checked **before** anything is loaded; a mismatch raises `ConfigError`. `{}` disables the check |
| `threshold` | `0.5` | minimum entity score, in ]0, 1] |
| `min_person_words` | `1` | words required, over all the person spans of the text |
| `flag` | `[personne]` | categories that raise the flag; the others are only reported by `entities()` |
| `labels` | 22 model types → 8 categories | `{MODEL_TYPE: category}`; **required** for another model |
| `person_label` | `personne` | category counted by `min_person_words` |
| `threads` | onnxruntime/PyTorch default | intra-op threads |

The categories are the ones of `gliner-entities`: personne, email, telephone, adresse,
iban, numero_securite_sociale, carte_bancaire, numero_identite. The default flag is
persons only: in the study, letting addresses or ID numbers raise the flag added recall
but 15 to 30 false alarms on the 265 SecOps texts; the rules already catch e-mails,
phones, IBANs, NIR and cards.

**Measured** (2026-12-05, petri-decide 0.6.0 wheel, 1556 French texts: 360 with personal
data, 1156 without, 265 of them SecOps; result = `pii` rules OR model; shared 8-core CPU,
latencies indicative). The configuration was chosen on half of each corpus under a false
alarm bound (≤ the `gliner-entities` default), then reported on the whole corpus:

| Detector, configuration | Recall /360 | Names /210 | FP SecOps /265 | FP total /1156 | Rules + model, median | RAM after load | Weights |
|---|---|---|---|---|---|---|---|
| `gliner-entities` (Decide), 0.1, mpw 2 | 282 (78.3 %) | 141 | 4 | 20 | 76 ms | 1.7 GiB | 1.15 GB |
| nvidia/gliner-PII, 0.7, mpw 2 (not built in) | 307 (85.3 %) | 166 | 3 | 22 | 137 ms | 3.4 GiB | 1.78 GB |
| **`token-pii`, transformers**, 0.5, mpw 1 | **312 (86.7 %)** | **182** | **1** | **19** | 16 ms | 0.73 GiB | 1.23 GB |
| **`token-pii`, onnx int8 (default)**, 0.5, mpw 1 | 310 (86.1 %) | 180 | 1 | 20 | 21 ms | 1.0 GiB | 0.36 GB |
| YalenLabs/yalen-pii-ner-multilingual, 0.95 (not built in) | 293 (81.4 %) | 158 | 2 | 15 | 6 ms | 0.38 GiB | 0.54 GB |

The built-in detector, on the same corpus (test `tests/test_token_pii_real.py`, marker
`model`): onnx int8 310/360, 1/265 SecOps, 20/1156; see the CHANGELOG for the
transformers backend and every Python version.

**Recommendation**: `token-pii` with its defaults (onnx int8) for French or multilingual
text: the best recall measured, the fewest SecOps false alarms, no PyTorch. Keep
`gliner-entities` if you already depend on GLiNER2. In both cases revalidate on your own
traffic (see [SECURITY.md](../SECURITY.md#semantic-limits-of-the-pii-detectors)).

Errors are explicit, at configuration time for the options and at load time for the
model: a missing extra (`pip install "petri-decide[token-pii]"`), a model that is not a
token classifier (a GLiNER v1 directory is named as such, and `gliner-entities` now says
the same for a GLiNER v1 model instead of raising a raw `FileNotFoundError`), a label of
`labels` that the model does not produce, a wrong sha256. `petri-decide doctor` shows the
pins (`N file(s) pinned by sha256`) and loads the model with `--load-models`.

## Per-label thresholds

Require high confidence for automatic routes and accept low confidence for the human
route:

```yaml
labels:
  self_service: {transition: route_self, tau: 0.85, description: "..."}
  securite:     {transition: route_secu, tau: 0.50, description: "..."}
```

## Conformal prediction (recommended in production)

A `tau` threshold chosen by hand says nothing about the real error rate. Conformal
prediction calibrates a threshold on labeled examples and gives a **guarantee**: the right
route belongs to the predicted set with a probability of at least `1 - alpha`, whatever
the router, as long as production resembles the calibration data.

- set with **one** correctly calibrated label → automatic route
  (reason `conformal_singleton`);
- **all** routes forbidden by the active constraints → `fallback`
  (`all_forbidden`, as in `tau` mode): a fallback imposed by a rule, to distinguish from
  the uncertainty fallbacks below (in 0.4.0, this case came out as `conformal_empty`);
- empty set → `fallback` (`conformal_empty`);
- set with several labels → `fallback` (`conformal_ambiguous`);
- set that contains an **under-calibrated** label → `fallback`
  (`conformal_undercalibrated`), even if it is reduced to that label.
- every label of the set (before the constraints) is forbidden and **redirected** by the
  constraints to one single allowed label → automatic route to that label
  (`conformal_redirected`, 0.6.0, empty `prediction_set`).

**Why a redirected decision is routed automatically.** `conformal_redirected` carries no
conformal guarantee on the label it routes to, and says so (0.5.0 wrongly reported it as
`conformal_singleton`). The route is decided by a rule the workflow author wrote: with
`{when: pii, forbid: [cloud], redirect: local}`, every request flagged `pii` that would
have gone to `cloud` goes to `local`. The conformal set still bounds the router error
("the right route is `cloud`, with probability ≥ 1 − α"), and the constraint states what
to do with exactly those requests; the `tau` mode moves their probability to the same
label (then subject to `tau`). The decision is only made when the whole set is redirected
to **one** allowed label: if one label of the set has no `redirect`, or if the targets
differ, the request goes to the fallback (`conformal_empty`). To keep the fallback for
these requests too, declare the constraint **without** `redirect`: the forbidden labels
then leave the set empty and the request goes to the fallback (`conformal_empty`). Count
`conformal_redirected` separately in dashboards: it measures how often the rule, not the
classifier, chose the route.

There is deliberately no option to change this rule in 0.6.0 (decision of 2026-12-04):
the behavior is the one documented here, and the constraint without `redirect` above is
the way to send these requests to the fallback.

Labels forbidden by an active constraint are removed from the predicted set
(`prediction_set` in the decision and the audit is the set **after** this removal). The
presence of an under-calibrated label is checked **before** this removal: an
under-calibrated label is always included, so it sends to the fallback even when it is
forbidden for this text.

Calibration measures the **router alone** (raw probabilities, without detectors or
constraints): the guarantee is about the router, and the constraints are still applied at
each decision. See the [Calibration guide](calibration.md#what-calibration-measures-the-router-alone).

```bash
petri-decide calibrate workflow.yaml calibration.jsonl --conformal --alpha 0.05 \
    --mode mondrian --out tri.json --eval evaluation.jsonl
```

then, in the decision point: `conformal: tri.json`.

- `mondrian` (default): one threshold per label, guarantee **per label**, to prefer for
  critical routes. At least `⌈(1 - α) / α⌉` examples per label are needed (19 for
  α = 0.05, 9 for α = 0.1); otherwise the threshold of the label is zero, it is always
  included and **any set that contains it goes to the fallback**: in practice the whole
  point goes to the fallback until a recalibration with enough examples (safe by
  default). The command says so.
- `global`: a single threshold, guarantee on average only. With fewer than
  `⌈(1 - α) / α⌉` examples in total, everything goes to the fallback.

In practice, `⌈(1 - α) / α⌉` is a theoretical minimum: with 7 to 8 examples per label at
α = 0.1, **0 %** of the requests were routed automatically (measured, GLiNER, 12 labels),
and at α = 0.2 the singletons were only right 46 % of the time. Prefer `--mode global` as
long as you have fewer than ~30 examples per label; in global mode, on the same data, the
measured coverage was 88.3 % for a 90 % target.

A label is **under-calibrated** if its threshold is zero, or if the `counts` of the
calibration file give fewer than `⌈(1 - α) / α⌉` examples for it (a label missing from
`counts` counts as 0); if `counts` is missing from the file, only the zero threshold
counts. The file format (`petri-decide/conformal@1`) is unchanged. The "auto routing"
shown by `calibrate --eval` applies the same rule.

**Out-of-scope requests.** In conformal mode, the **empty** set is what sends a request
no label covers to the fallback. A smaller `alpha` widens the sets: some out-of-scope
requests then become singletons and are routed. Measured on CLINC150 (10 domains, local
TF-IDF classifier): 18 % of the out-of-scope requests routed at `alpha = 0.1`, 46 % at
`alpha = 0.05`. Put out-of-scope examples (`"label": "fallback"`) in the `--eval` set to
measure this rate (`out of scope routed`, 0.6.1); they are not used to fit the
thresholds (see [Calibration](calibration.md#2-build-the-labeled-sets)).

To do: evaluate on a **separate** set (`--eval`), recalibrate at each change of model,
label descriptions, quantization (INT8) or type of requests. The fingerprint of the
calibration is recorded in the provenance and in the configuration fingerprint: a
checkpoint created with another calibration is not resumed by default.

## `tau` sweep

Complete approach (descriptions suited to GLiNER, labeled sets, choosing and checking
`tau`): [Calibration guide](calibration.md).

```bash
petri-decide calibrate workflow.yaml labeled.jsonl
```

shows the number of **usable** examples (malformed inputs, which would never be routed,
are counted separately) then, for each threshold, the **auto routing** (share decided
without fallback, also called routing coverage), the accuracy on that share and the
fallback rate. Labels that have their own `tau` keep it.

With `--target-accuracy 0.9` (or `90`), the command **recommends** the `tau` that routes
the most requests automatically while keeping at least 90 % accuracy on the routed share
(on a tie, the highest), and shows it to copy into the configuration. Below 30 routed
examples, the estimate is flagged as unreliable. `--json` gives the table, the
recommendation and the warnings for a script
(`petri_decide.routing.calibration.recommend_tau` in Python).

Do not confuse this "auto routing" with the **conformal coverage** shown by
`--conformal --eval` (share of the examples whose true label is in the predicted set,
target ≥ 1 − α). The evaluation must be done on a set **disjoint** from the calibration
set: the command reports the shared examples (coverage then optimistic);
`routing.calibration.shared_examples(calibration, evaluation)` does the same check in
Python.

## Routers

- `keyword`: no dependency, to prototype and test. Keywords are case-insensitive word
  prefixes (`compar` matches "comparer", "comparaison").
- `strands-decider` (recommended since 0.8.0): Strands Decider 2B, run locally, see
  [below](#the-strands-decider-router-080).
- `gliner` (legacy since 0.8.0, still supported): GLiNER2.5-Decide through `gliner2` and PyTorch, run locally
  (`pip install "petri-decide[gliner]"`, which installs `gliner2[local]`: PyTorch,
  `transformers` ≥ 5.10, `peft`). Pin the model with `revision:` (a 40-character
  commit, see [Supply chain](#supply-chain-pinning-models-and-exports)).
- `gliner-onnx` (legacy since 0.8.0, still supported): ONNX export, onnxruntime without PyTorch (`pip install
  "petri-decide[onnx]"`). Stay on the **fp32** model (`model.onnx`, default): see
  [INT8](#int8-avoid-with-the-multilingual-export).
- `python`: your router, declared in the YAML (see [Custom detectors](#custom-detectors))
  or passed in Python; any object that has `probabilities(text, labels, instruction)`.

**Few-shot (`few_shot`, since 0.4.1).** The `examples` of a point are first of all
**checks** (`verify`, `doctor`). With `router: {type: gliner | gliner-onnx, …,
few_shot: true}`, the examples whose `expect` is a label (not `fallback`) are also placed
in the model prompt (`[EXAMPLE] text [OUTPUT] label`), identically for both routers (ONNX
and PyTorch give the same probabilities within 2e-6, measured). Disabled by default: in
0.4.0, `gliner` always injected them and `gliner-onnx` never did; and, measured on the
reference workflow (ONNX export GLiNER2.5-multi-Decide), injecting its two control
examples takes the accuracy from 28/30 to 15/30 (12/15 to 6/15 on the control set), while
making these checks circular. Enable it only if a measurement on **your** labeled sets
justifies it, then **recalibrate**. An ONNX export whose runtime (`gliner_onnx.py`) does
not accept `examples` is refused with `few_shot: true` (it used to be silently ignored);
`petri-decide doctor` tells what the model sees.

A missing dependency raises a `ConfigError` that names the missing module and the extra
to install.

**Loading on demand, shared model.** Building a `gliner` or `gliner-onnx` router only
checks the dependencies and the files of the export (clear immediate error if
`model.onnx` or `tokenizer.json` is missing); the model (several seconds) is loaded on the
first routed text, or right away with `router.load()`. Routers that designate the same
model (same export and same `model_file`, or same repository and same `device`) share a
single instance in the process, including between several `Orchestrator` objects built on
the same configuration. `shared=False` gives a private instance;
`petri_decide.routing.clear_shared_models()` frees the memory: it forgets the GLiNER,
`gliner-entities` and `token-pii` models and, since 0.8.0, the Strands Decider engines of
the `strands-decider` router (dropped even if a router still holds them).

A router passed in Python replaces the one of the configuration, for one point or for
all:

<!-- doc-test: fragment (context variables: cfg, MyScoring) -->
```python
from petri_decide import GlinerRouter, Orchestrator

Orchestrator(cfg, router={"tri": GlinerRouter(threads=4), "decision": MyScoring()})
```

### The `strands-decider` router (0.8.0)

[Strands Decider](https://github.com/strands-labs/strands-decider) (Apache-2.0) is a
2B decision model: the Qwen3.5-2B torso without its LM head, a LoRA adapter and a pointer
head that scores the options of a question. `petri-decide` asks it one `choice` question
per text: the options are the labels of the point (their `description` is the
criterion), the question is the `instruction` of the point.

```bash
pip install "petri-decide[strands-decider]"   # strands-decider 0.4.x, PyTorch, transformers 5
```

```yaml
router: {type: strands-decider}   # pinned default: strands-decider-2B-qwen3.5-v1-2610
```

Options: `model` (Hugging Face repository or local checkpoint), `revision` (40-character
commit), `sha256` (files of the checkpoint), `base_sha256` (files of the base model),
`device` (`cpu` by default), `threads`, `default_instruction`.

**Supply chain.** The default model, its revision, the sha256 of its 8 files (those of
the official `MANIFEST.sha256`) and the base `Qwen/Qwen3.5-2B-Base` (commit and sha256 of
its weights and configuration) are pinned. Every hash is checked **before** any load;
pickle files (`.pt`, `.bin`, `.pkl`, …) are never downloaded and are refused in a local
checkpoint (`head.safetensors` and `lora/adapter_model.safetensors` are required);
`trust_remote_code` is never used. An unpinned revision raises a `SupplyChainWarning`
(a `ConfigError` with `PETRI_DECIDE_STRICT_SUPPLY_CHAIN=1`), and so, since the 0.8.0
reviews, do weights or a base model without sha256: a checkpoint whose `sha256` does not
list `head.safetensors` and `lora/adapter_model.safetensors` (an empty `sha256: {}`,
another commit of the default model, a local directory), or an empty `base_sha256`. The
strict mode therefore requires the hashes, not only the commit.

**Local checkpoint.** In a configuration, a relative `model` path is resolved from the
configuration folder (`models/sd` or `./models/sd`), never from the current directory; in
Python, write it `./…`, `../…`, `~/…` or absolute. A path written that way that is not a
directory is a `ConfigError` ("local directory not found"): it never falls back on a
download of a Hub repository of the same name, and a directory of the current folder
named like a repository does not replace it. `describe()` reports the base model named by
the files of a local checkpoint, `Qwen/Qwen3.5-2B-Base` at its pinned commit for the
default model, and `null` for another Hub checkpoint (its base is fixed by `model` and
`revision`).

**Probabilities.** Each probability returned by the package must be a number between 0
and 1: a string (`"0.9"`), a boolean, `null`, `NaN` or an infinity is a
`ContractViolation`, and the gate falls back. A sum above 1 by at most half a unit of the
4th decimal per label (the package rounds to 4 decimals) is renormalized, proportions
kept; any other sum is left to the gate (`sum > 1`: fallback).

**Measured on this repository** (CPU, 8 threads, Python 3.13, torch 2.15 CPU, default
pinned model, scaffold workflow `simple` / `complexe` / `humain`): load with the sha256
checks 18.4 s (files already in the cache), peak memory 9.6 GB (the weights are upcast to
fp32 on CPU), latency p50 707 ms, p95 841 ms per text, top-1 label correct on 41/45 texts
of the scaffold labeled sets (27/30 `labeled.jsonl`, 14/15 `labeled_eval.jsonl`). Plan
for that memory; calibrate `tau` on your own labeled set (`petri-decide calibrate`), the
`tau: 0.6` of the template is not measured for this model.

### Supply chain: pinning models and exports

A GLiNER model is downloaded from Hugging Face and an ONNX export ships a `gliner_onnx.py`
that is **executed** when it loads. Since 0.6.0 both can be pinned, and
`petri-decide doctor` warns when they are not:

```yaml
routing:
  router:
    type: gliner
    model: fastino/GLiNER2.5-multi-Decide
    revision: 36e46e4c94b7307e8bd59b23b6dfa36519a23269   # commit, not a branch
detectors:
  pii_ner: {type: gliner-entities, options: {revision: 36e46e4c94b7307e8bd59b23b6dfa36519a23269}}
```

```yaml
routing:
  router:
    type: gliner-onnx
    export_dir: exports/decide
    sha256:                       # sha256sum gliner_onnx.py model.onnx
      gliner_onnx.py: <64 hexadecimal characters>
      model.onnx: <64 hexadecimal characters>
```

- `revision` takes a commit, a tag or a branch; only a full commit (40 hexadecimal
  characters) cannot move. The commit above is the head of
  `fastino/GLiNER2.5-multi-Decide` on 2026-11-05 (read from the Hugging Face API on
  2026-11-28). Two routers on the same model but different revisions do not share their
  instance.
- `sha256` accepts `gliner_onnx.py`, the `model_file` and `tokenizer.json`. The digests
  are checked **before** `gliner_onnx.py` is executed; a mismatch raises `ConfigError`
  and nothing runs. Hashing a 1.1 GB `model.onnx` took 0.8 to 2.2 s at startup on our
  machine (2 ms for `gliner_onnx.py`): pinning `gliner_onnx.py` alone already covers the
  executed code.
- The provenance (`describe()`, and the `routing_context` of a conformal calibration)
  now includes the revision, the task, the default instruction, the few-shot examples
  and, for ONNX, the export directory, the fingerprints of `gliner_onnx.py` and
  `tokenizer.json`, the size of the model and the threads: two different exports no
  longer have the same provenance.
- **GLiNER2 does not pin the tokenizer** (found 2026-12-05, `gliner2` 2.2.0):
  `revision` is passed for `config.json`, the encoder configuration and
  `model.safetensors`, but `gliner2/processor.py:52` loads the tokenizer with
  `AutoTokenizer.from_pretrained(model_name)`, without the revision, so the tokenizer
  files come from `main`. Until gliner2 fixes it, pin a GLiNER2 model with a **local
  path** to a downloaded snapshot (`model: /models/GLiNER2.5-multi-Decide`) and check its
  files with `sha256sum`. `token-pii` downloads every file at the pinned revision and
  loads from that directory, so it is not affected.
- The `[gliner]` extra requires `transformers >= 5.10` (every 4.x has published
  vulnerabilities, including code execution when loading a model) and `gliner2 >= 2.2`.
  On four control texts, `gliner2 2.2.0` gave the same probabilities and entities with
  `transformers 4.57.6` and `5.24.1` (0.6.0 measurement, pinned revision).

## Tuning a GLiNER router: what you need to know

Findings **measured** on 8 October 2026 with GLiNER2.5-multi-Decide (fp32 ONNX export and
PyTorch), on 180 French sentences from MASSIVE 1.1 (12 intents, 15 per intent), unless
stated otherwise. These are orders of magnitude on short voice commands: **measure on your
data** (see the [Calibration guide](calibration.md)).

### What the model sees

GLiNER reads **a single sequence**: `route: <instruction>`, each label with its
description, then the text (lowercased). Consequences:

- **task name**: `route` by default; since 0.5.0 it can be changed with
  `router: {task: intent}` (both GLiNER routers). It is part of what the model reads:
  measure and recalibrate after a change;
- **empty instruction**: the `gliner` router (PyTorch) sends no instruction, while the
  `gliner-onnx` router sends `Which label fits?` (historical default, kept so that existing
  calibrations stay valid). Since 0.5.0, `router: {default_instruction: ""}` on
  `gliner-onnx` sends no instruction either, so that both routers build exactly the same
  prompt (or set the same `default_instruction` text on both). Better still, **always set
  `instruction`**, in the language of the requests; its measured effect is small (3 to 4
  points at most); `petri-decide doctor` points out a `gliner-onnx` point that relies on
  the historical default;
- **reserved markers**: `(`, `)`, `[P]`, `[L]`, `[C]`, `[E]`, `[R]`, `[DESCRIPTION]`,
  `[EXAMPLE]` and `[OUTPUT]` belong to the GLiNER2 prompt syntax. The loader refuses
  parentheses in label names and descriptions for every router, and since 0.5.0 refuses
  all these markers in the `instruction`, the label descriptions and the few-shot example
  texts of a GLiNER point (gliner2 refuses them too; see [migration](migration-0.5.md));
- descriptions are added to the prompt: 12 described labels = 337 schema tokens for ~15
  sentence tokens. The more described labels, the slower and the less accurate (60
  described intents: 36.8 % accuracy and ~3.6 s per message; 60 names alone: 55.2 %).

### Text length: lower `max_chars`

The model judges **the whole text**. A short request drowned in 100 off-topic words (~300
tokens) changed decision; at ~2,500 tokens, one message cost 13.6 s.
Since 0.5.0 a `gliner` or `gliner-onnx` point loaded from a configuration defaults to
`max_chars: 2000` (20000 before, still the default of the other routers), and `verify`
(hence `doctor`) warns when a GLiNER point accepts more than 2000 characters. For short
requests, a lower value (around 1,000 characters) is better; a longer text becomes a
malformed input (transition `error`, to send to review); for e-mails or documents,
extract the request first. To keep the 0.4 limit, write `max_chars: 20000` on the point
(the warning stays).

### INT8: avoid with the multilingual export

Measured on `model_int8.onnx` against `model.onnx` (fp32): same best label for only
35.6 % of the sentences, accuracy 38.3 % against 59.4 %; faster (217 ms against 399 ms per
message) and lighter (797 MB against ~1.5 GB). The order of the labels changes:
**recalibrating is not enough**. Keep `model_file: model.onnx` (default). PyTorch and fp32
ONNX give the same logits (gap ≤ 5e-5).

Since 0.5.0, `petri-decide doctor` warns when a `gliner-onnx` point uses an INT8 file (a
`model_file` whose name contains `int8`), and the router logs the same warning at
construction (logger `petri_decide.routing.gliner`). To measure your own export,
`petri-decide doctor workflow.yaml --compare-quantized` loads the fp32 and INT8 models and
runs the point's `examples` through both: same best label count and largest probability
gap. A disagreement is an **error** when the configured model is INT8 (exit code 1) and a
warning when it is fp32. With the reference workflow's 3 examples on the multilingual
export: same best label 2/3, largest gap 0.149. Three examples are a smoke test, not a
measurement: compare the accuracy on a labeled set before using INT8.

### Threads

`gliner` accepts `threads` (`torch.set_num_threads`, a process-wide setting).
Since 0.5.0, `gliner-onnx` accepts `threads` too: onnxruntime intra-op threads for this
session only (`SessionOptions.intra_op_num_threads`); without it onnxruntime uses all
cores, which hurts on a shared machine. The export's `GlinerOnnx` must accept a
`threads` argument (the reference `gliner_onnx.py` does); otherwise loading fails with a
`ConfigError` instead of silently ignoring the setting. Routers with different `threads`
values do not share a session.

```yaml
router: {type: gliner-onnx, export_dir: ./export_multi, threads: 3}
```

### Label bias and temperature

Since 0.5.0 two opt-in point keys correct the probabilities of any router before the
gate uses them: `bias` (per-label offsets fitted on unlabeled texts with
`petri-decide fit-bias`) and `temperature` (`softmax(z / T)`, fitted with
`petri-decide calibrate --fit-temperature`). On the study's sample, the bias fitted
without labels raised the accuracy of French names with descriptions from 59.4 % to
75.6 %, and the fitted temperature was below 1 (under-confident softmax). Details,
measurements and limits: [Calibration](calibration.md#optional-per-label-bias-and-temperature-050).

### Why there is no multi-label mode

GLiNER2 can score labels independently (a sigmoid per label, several labels per text).
petri-decide does not expose it, on purpose: a decision point consumes **one** token
and fires **one** route, the gate's contract is "probabilities in [0, 1], sum ≤ 1", and
both the `tau` threshold and the conformal guarantee are defined for one true label per
text. Independent scores would break the sum contract and the guarantee. When a text
can carry several intents, model them as separate decision points (each with its own
labels and fallback), or route to a human review when the conformal set has several
labels (`conformal_ambiguous`).

## Evaluating the routing (0.7.0)

`calibrate` measures the router alone to choose `tau`; `evaluate` measures what the
**full gate** does (tau, detectors, constraints, conformal set) on a labeled set, the
way production will see it:

```bash
petri-decide evaluate examples/claims/claims.yaml examples/claims/routing_eval.jsonl
petri-decide evaluate workflow.yaml eval.jsonl --router keyword --router gliner --json
```

Each line is `{"text", "label", "tags"}`: `label` is the expected label, a list of
acceptable labels (a request with several causes) or `fallback` (a human must decide:
ambiguous or out-of-scope request); `tags` name the case families reported separately
(`negation`, `paraphrase`, `typo`, `ambiguity`, `multi_label`, `out_of_scope`...). Each
case ends **routed right**, **routed wrong** (a label not expected, or an automatic route
where a human was expected: the error that costs, executed without anyone looking) or
**not routed** (fallback or error transition: it costs a review). The report gives the
coverage, the fallback rate, the wrong automatic routes, the accuracy of the automatic
routes with its 95 % Wilson lower bound, precision and recall per label, the results per
family and the confusion matrix (counts only, no request text). `--router` replaces the
point's router (a type or a JSON mapping, repeatable) to compare routers on the same
set; a router whose extra or model cannot be loaded is reported unavailable.

**A routing score is not a probability that the business decision is right.** It ranks
the labels for one router; the rates of the report hold for cases like those of the set,
not for others. Keep the fallback to a human, size `tau` or the conformal `alpha` on
the wrong automatic routes you accept, and add the families that fail to the set rather
than rules to the router.

The claims example (`examples/claims/routing_eval.jsonl`, 45 French cases) measured with
the `keyword` router of `claims.yaml` (0.7.0):

| Family | Cases | Right | Wrong | Fallback |
|---|---|---|---|---|
| nominal | 8 | 8 | 0 | 0 |
| negation ("Aucun incendie…", "Ce n'est pas un bris de glace…") | 8 | 1 | 3 | 4 |
| paraphrase | 8 | 0 | 0 | 8 |
| typo | 6 | 1 | 0 | 5 |
| ambiguity | 5 | 0 | 0 | 5 |
| multi_label | 5 | 2 | 0 | 3 |
| out_of_scope | 5 | 0 | 0 | 5 |

Overall: 33 % routed automatically, 80 % of them right (95 % lower bound 55 %), 3 wrong
automatic routes out of 45, all on negations: a keyword router sees "incendie" in
"Aucun incendie" and has no way to read the negation. Paraphrases and typos go to the
fallback (a review, not an error). This is why keyword routing is for trials and
sharply worded requests; a model router must be measured on the same set before it
replaces it (`--router gliner` or `gliner-onnx`, with the extra installed and the model
reachable: the measure above could not include them, the model hub was not reachable
from the environment where it was taken).

## Several decision points

`routing` accepts a list. Example: triage at the entrance, then a decision on the summary
produced after a fan-in (`examples/claims/claims.yaml`):

```yaml
- name: decision
  source: decision
  field: synthese          # written by the summary executor (store: synthese)
  fallback: route_investigate
```

If `field` is missing from `task.data`, the input is malformed (`error` transition of the
point, otherwise `MalformedInput`).

## Malformed input, failing router

- **Malformed input** (empty, control characters, too long, `field` missing): the
  decision takes the `error` transition of the point. Without `error`, the run stops with
  `MalformedInput`; `verify` reports it with a warning ("point … without an error
  transition"). Declare `error` so that every run ends in a final state.
- **Router failing or out of contract** during a run (exception, probabilities outside
  `[0, 1]`, sum > 1, missing labels: `ContractViolation`): the run no longer stops. The
  decision goes to the **fallback** of the point (`fallback`, reason `router_error`): the
  request is not at fault, it is handed to the cautious path (often a human) rather than
  rejected. The `decision` event carries `error_type` and `error_hash` (never the
  message), and the message is added to `result.errors`. `Orchestrator.decide()` (and
  `petri-decide try`) always raises the exception, to diagnose the router.
