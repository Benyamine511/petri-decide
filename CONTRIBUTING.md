# Contributing to petri-decide

Thank you for your interest! This guide describes how to prepare a contribution that
passes continuous integration the first time. All participation follows the
[code of conduct](CODE_OF_CONDUCT.md); a security flaw is reported privately (see
[SECURITY.md](SECURITY.md)), never in a public issue.

Bugs, questions and proposals go to the [issue tracker](https://github.com/Benyamine511/petri-decide/issues); changes are
proposed as pull requests on [github.com/Benyamine511/petri-decide](https://github.com/Benyamine511/petri-decide). Maintainer:
Benyamine Mazouni ([mazouni.benyamine0@gmail.com](mailto:mazouni.benyamine0@gmail.com)).

## Setting up the environment

Python 3.11 or newer.

```bash
git clone https://github.com/Benyamine511/petri-decide.git && cd petri-decide
python -m venv .venv && . .venv/bin/activate       # Windows: .venv\Scripts\activate
pip install -e ".[dev]"                             # add [onnx] for the ONNX tests
```

## The checks (those of the CI)

```bash
ruff check .                # rules in pyproject.toml (including Google docstrings)
ruff format --check .       # including the Python blocks of the Markdown pages
mypy                        # strict mode
pytest                      # PETRI_REAL_LLM=1 for the real test (key required)
```

The suite includes the docstring examples (`tests/test_docstring_examples.py`) and the
documentation snippets (`tests/test_doc_snippets.py`, see below). With `pytest-xdist`,
`pytest -n auto` runs it in parallel.

## Project rules

- **A documented guarantee is a contract.** A change to an observable behavior (CLI
  output, audit event, YAML format, default value, public signature) comes with a test,
  a [CHANGELOG](CHANGELOG.md) entry and, if a user has to act, a migration note
  (`docs/migration-*.md`) with the configuration line that restores the old behavior.
- **Every fix has its test**, which fails without the fix.
- **Short commits, one topic per commit**, each with a green CI.
- **No secret** in code, tests, examples or logs: keys are read from environment
  variables (`api_key_env`), never displayed.
- The core depends only on PyYAML: any other dependency goes into an extra
  (`pyproject.toml`) and is imported on demand, with a `ConfigError` that names the extra
  to install.
- Machine-readable identifiers are stable: decision reasons (`all_forbidden`...), audit
  event names and fields, YAML keys and CLI option names do not change without a
  migration note.

## Code and docstring style

- Everything in **English**: identifiers, docstrings, comments, error messages, CLI
  output and documentation (a French translation of the README is kept in
  [README.fr.md](README.fr.md)).
- **Google**-style docstrings: a summary sentence ending with a period, then `Args:`,
  `Returns:`, `Raises:` as needed, and an executable `Example:` (doctest) for entry
  points. Every public object (`__all__`) is documented, with all its parameters.
- Complete types (`mypy --strict`); `from __future__ import annotations` at the top of
  every module that defines code (`__init__.py` files that only re-export are exempt).
- A broad exception (`except Exception`) is allowed only with its justification:
  `# noqa: BLE001 (reason)`.

## Documentation

- Pages live in `docs/`; the API reference (`docs/api.md`) is **generated**: after
  changing a signature, a docstring or `__all__`, run `python scripts/gen_api_doc.py` (a
  test checks that it is up to date).
- Snippets are tested: a `python` block must run as is in a project created by
  `petri-decide init my-project`; if it depends on context variables (`cfg`, a custom
  policy...), precede it with `<!-- doc-test: fragment (context variables: cfg) -->`:
  it is then compiled and its imports checked. `console` sessions (`$ petri-decide ...`)
  are replayed and their output compared; end a line with `...` to compare only its
  beginning.
- Every new configuration key appears in `docs/configuration.md`, every new CLI option
  in the table of `docs/cli.md` (two tests check it).
- A figure quoted in the documentation (accuracy, latency...) comes from a reproducible
  measurement: state the dataset and the conditions.

## Releasing (maintainer)

1. Set the version in `pyproject.toml` and `src/petri_decide/_version.py`, date the
   CHANGELOG section, check the migration note.
2. Run the checks above, then `python -m build && twine check --strict dist/*`.
3. Tag and push the tag: `git tag v0.5.0 && git push origin v0.5.0`. The `Publish`
   workflow (`.github/workflows/publish.yml`) refuses a tag that does not match the
   version, rebuilds, checks and publishes on PyPI through Trusted Publishing.

One-time setup on pypi.org: add a trusted publisher for the project (owner
`Benyamine511`, repository `petri-decide`, workflow `publish.yml`, environment `pypi`)
and create the `pypi` environment in the repository settings. No API token is stored.
