"""The documentation snippets are run or checked by the suite.

For each code block of the Markdown pages (README, docs/, examples/, community files):

- ``python``: run as is in a starter project (``petri-decide init my-project``,
  ``workflow.yaml`` copied to the root, ``audit.jsonl`` produced by a run). A block
  preceded by ``<!-- doc-test: fragment ... -->`` depends on context variables (``cfg``, a
  custom policy…): it is only compiled, its ``petri_decide`` imports are resolved, and any
  public API name it uses must be imported in it;
- ``console``: each ``$ petri-decide ...`` command is run (in page order, in an empty
  folder) and the lines shown by the documentation must appear in the real output, in the
  same order (a line ending with ``...`` is compared on its beginning); ``doctor`` depends
  on the machine and is only parsed;
- ``bash``: each ``petri-decide ...`` line is parsed by the CLI parser;
- ``yaml``: parsed by ``yaml.safe_load``;
- relative links: existing file and, for ``#anchor``, existing heading (GitHub slug).

The options of each subcommand must also appear in the table of ``docs/cli.md``.
"""

from __future__ import annotations

import ast
import builtins
import contextlib
import importlib
import io
import os
import re
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest
import yaml

import petri_decide
from helpers import REPO_URL, ROOT
from petri_decide import cli

_COMMUNITY = ("CONTRIBUTING.md", "SECURITY.md", "CODE_OF_CONDUCT.md")
PAGES = [
    ROOT / "README.md",
    ROOT / "README.fr.md",
    ROOT / "CHANGELOG.md",
    ROOT / "examples" / "README.md",
    ROOT / "examples" / "llm" / "README.md",
    *sorted((ROOT / "docs").glob("*.md")),
    *(ROOT / name for name in _COMMUNITY if (ROOT / name).exists()),
]
_FENCE = re.compile(r"^```(\w*)\n(.*?)^```", re.S | re.M)
_FRAGMENT = "<!-- doc-test: fragment"
_LINK = re.compile(r"\]\(([^)\s]+)\)")
_HEADING = re.compile(r"^#{1,6} (.+)$", re.M)
# doctor describes the machine (Python version, extras, variables): output not comparable.
_MACHINE_DEPENDENT = {"doctor"}


@dataclass(frozen=True)
class Block:
    """A code block of a page."""

    page: Path
    line: int
    language: str
    body: str
    fragment: bool

    @property
    def id(self) -> str:
        return f"{self.page.relative_to(ROOT)}:{self.line}"


def _blocks(language: str) -> list[Block]:
    found = []
    for page in PAGES:
        text = page.read_text(encoding="utf-8")
        for match in _FENCE.finditer(text):
            if match.group(1) != language:
                continue
            before = text[: match.start()].rstrip("\n").rsplit("\n", 1)[-1]
            found.append(
                Block(
                    page=page,
                    line=text.count("\n", 0, match.start()) + 1,
                    language=language,
                    body=match.group(2),
                    fragment=before.startswith(_FRAGMENT),
                )
            )
    return found


def _id(block: Block) -> str:
    return block.id


PYTHON = _blocks("python")
CONSOLE = _blocks("console")
BASH = _blocks("bash")
YAML = _blocks("yaml")


def _clean_env() -> dict[str, str]:
    # No key or token is passed to the snippets (unsigned audit, no LLM).
    return {k: v for k, v in os.environ.items() if not k.endswith(("_KEY", "_TOKEN"))}


@pytest.fixture(scope="module")
def starter_project(tmp_path_factory: pytest.TempPathFactory) -> Path:
    base = tmp_path_factory.mktemp("doc-sandbox")
    env = _clean_env()
    with contextlib.chdir(base):
        assert cli.main(["init", "my-project"], out=io.StringIO(), err=io.StringIO()) == 0
    shutil.copy(base / "my-project" / "workflow.yaml", base / "workflow.yaml")
    code = (
        "import petri_decide\n"
        "from petri_decide import JsonlAuditSink\n"
        "petri_decide.load('workflow.yaml', audit=JsonlAuditSink('audit.jsonl'))"
        ".run('Compare les offres A et B')\n"
    )
    subprocess.run([sys.executable, "-c", code], cwd=base, env=env, check=True, timeout=120)
    return base


def test_documentation_has_snippets_of_each_kind():
    assert len(PYTHON) >= 15
    assert len(CONSOLE) >= 3
    assert len(BASH) >= 10
    assert len(YAML) >= 5
    assert any(not block.fragment for block in PYTHON)


@pytest.mark.parametrize("block", [b for b in PYTHON if not b.fragment], ids=_id)
def test_python_snippet_runs(block: Block, starter_project: Path, tmp_path: Path):
    sandbox = tmp_path / "sandbox"
    shutil.copytree(starter_project, sandbox)
    proc = subprocess.run(
        [sys.executable, "-c", block.body],
        cwd=sandbox,
        env=_clean_env(),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
        check=False,
    )
    assert proc.returncode == 0, f"{block.id}:\n{proc.stderr}"


def _imported_names(tree: ast.Module) -> set[str]:
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update((alias.asname or alias.name).split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            names.update(alias.asname or alias.name for alias in node.names)
    return names


@pytest.mark.parametrize("block", [b for b in PYTHON if b.fragment], ids=_id)
def test_python_fragment_compiles_and_imports_what_it_uses(block: Block):
    tree = ast.parse(block.body, filename=block.id)
    compile(tree, block.id, "exec")
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("petri_decide"):
            module = importlib.import_module(str(node.module))
            for alias in node.names:
                assert hasattr(module, alias.name), f"{block.id}: {node.module}.{alias.name}"
    used = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    public = set(petri_decide.__all__) - set(dir(builtins))
    missing = sorted((used & public) - _imported_names(tree))
    assert not missing, f"{block.id}: petri_decide names used without import: {missing}"


def _commands(block: Block) -> list[tuple[list[str], list[str]]]:
    """``$ petri-decide`` commands of a console block, with the lines shown."""
    commands: list[tuple[list[str], list[str]]] = []
    for line in block.body.splitlines():
        if line.startswith("$ "):
            argv = shlex.split(line[2:])
            assert argv[0] == "petri-decide", f"{block.id}: {line}"
            commands.append((argv[1:], []))
        elif line.strip():
            assert commands, f"{block.id}: output without a command"
            commands[-1][1].append(line.rstrip())
    return commands


def _assert_shown_lines_in_output(expected: list[str], actual: str, where: str) -> None:
    lines = actual.splitlines()
    position = 0
    for shown in expected:
        prefix = shown[:-3].rstrip() if shown.endswith("...") else None
        for index in range(position, len(lines)):
            got = lines[index].rstrip()
            if got == shown or (prefix is not None and got.startswith(prefix)):
                position = index + 1
                break
        else:
            pytest.fail(
                f"{where}: documented line missing from the real output:\n{shown}\n"
                f"--- real output ---\n{actual}"
            )


@pytest.mark.parametrize("page", sorted({b.page for b in CONSOLE}), ids=lambda p: p.name)
def test_console_sessions_print_what_is_documented(page: Path, tmp_path: Path, monkeypatch):
    for key in [k for k in os.environ if k.endswith(("_KEY", "_TOKEN"))]:
        monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)
    for block in (b for b in CONSOLE if b.page == page):
        for argv, shown in _commands(block):
            if argv[0] in _MACHINE_DEPENDENT:
                cli._parser().parse_args(argv)
                continue
            out, err = io.StringIO(), io.StringIO()
            code = cli.main(argv, out=out, err=err)
            output = out.getvalue() + err.getvalue()
            assert code == 0, f"{block.id}: petri-decide {shlex.join(argv)}\n{output}"
            _assert_shown_lines_in_output(shown, output, f"{block.id} ({argv[0]})")


def _cli_lines(block: Block) -> list[str]:
    lines = []
    for raw in block.body.replace("\\\n", " ").splitlines():
        line = raw.strip()
        if line.startswith("petri-decide "):
            lines.append(re.split(r"\s+#\s", line)[0])
    return lines


@pytest.mark.parametrize("block", [b for b in BASH if _cli_lines(b)], ids=_id)
def test_bash_cli_lines_parse(block: Block):
    parser = cli._parser()
    for line in _cli_lines(block):
        argv = ["x" if arg == "..." else arg for arg in shlex.split(line)[1:]]
        err = io.StringIO()
        try:
            with contextlib.redirect_stderr(err):
                parser.parse_args(argv)
        except SystemExit:
            pytest.fail(f"{block.id}: {line}\n{err.getvalue()}")


@pytest.mark.parametrize("block", YAML, ids=_id)
def test_yaml_snippet_parses(block: Block):
    assert yaml.safe_load(block.body) is not None


def _slug(title: str) -> str:
    slug = re.sub(r"[`*_]", "", title.strip().lower())
    slug = re.sub(r"[^\w\- ]", "", slug)
    return slug.replace(" ", "-")


def _anchors(page: Path) -> set[str]:
    text = _FENCE.sub("", page.read_text(encoding="utf-8"))
    anchors: set[str] = set()
    seen: dict[str, int] = {}
    for title in _HEADING.findall(text):
        slug = _slug(title)
        count = seen.get(slug, 0)
        seen[slug] = count + 1
        anchors.add(slug if count == 0 else f"{slug}-{count}")
    return anchors


def _repo_relative(target: str) -> str | None:
    """Repository path of an absolute link to this repository (README on PyPI), else None."""
    for kind in ("blob", "tree"):
        prefix = f"{REPO_URL}/{kind}/main/"
        if target.startswith(prefix):
            return target[len(prefix) :]
    return None


@pytest.mark.parametrize("page", PAGES, ids=lambda p: str(p.relative_to(ROOT)))
def test_internal_links_and_anchors_exist(page: Path):
    text = _FENCE.sub("", page.read_text(encoding="utf-8"))
    for target in _LINK.findall(text):
        local = _repo_relative(target)
        if local is None and target.startswith(("http://", "https://", "mailto:")):
            continue
        path_part, _, anchor = (local if local is not None else target).partition("#")
        base = ROOT if local is not None else page.parent
        destination = (base / path_part).resolve() if path_part else page
        assert destination.exists(), f"{page.name}: broken link {target}"
        if anchor and destination.suffix == ".md":
            assert anchor in _anchors(destination), f"{page.name}: missing anchor {target}"


@pytest.mark.parametrize("page", ["README.md", "README.fr.md"])
def test_readme_links_are_absolute(page: str):
    """The README is also the PyPI page, where relative links are broken."""
    text = _FENCE.sub("", (ROOT / page).read_text(encoding="utf-8"))
    for target in _LINK.findall(text):
        assert target.startswith(("https://", "mailto:")), f"{page}: relative link {target}"
        if "github.com" in target:
            assert target.startswith(REPO_URL), f"{page}: unexpected repository {target}"


def test_every_cli_option_is_in_the_cli_table():
    table = [
        line
        for line in (ROOT / "docs" / "cli.md").read_text(encoding="utf-8").splitlines()
        if line.startswith("| `petri-decide ")
    ]
    subparsers = next(
        action
        for action in cli._parser()._actions
        if isinstance(action.choices, dict)  # sous-commandes
    )
    missing = []
    for name, sub in subparsers.choices.items():
        rows = [row for row in table if row.startswith(f"| `petri-decide {name} ")]
        assert rows, f"docs/cli.md: subcommand {name} missing from the table"
        for action in sub._actions:
            options = [o for o in action.option_strings if o.startswith("--") and o != "--help"]
            if options and not any(o in row for o in options for row in rows):
                missing.append(f"{name} {options[0]}")
    assert not missing, f"options missing from the table of docs/cli.md: {missing}"


def test_every_configuration_key_is_in_the_reference():
    from petri_decide.config import loader
    from petri_decide.execution import factory as executors
    from petri_decide.routing import factory as routers
    from petri_decide.routing import plugins

    text = (ROOT / "docs" / "configuration.md").read_text(encoding="utf-8")
    keys = (
        loader._TOP_KEYS
        | loader._NET_KEYS
        | loader._TRANSITION_KEYS
        | loader._POINT_KEYS
        | loader._LABEL_KEYS
        | {"when", "forbid", "redirect", "text", "expect"}
        | plugins.DETECTOR_KEYS
        | set().union(*routers._ALLOWED.values())
        | set().union(*executors._ALLOWED.values())
    )
    missing = sorted(key for key in keys if f"`{key}`" not in text)
    assert not missing, f"configuration keys missing from docs/configuration.md: {missing}"


def test_api_reference_is_up_to_date_and_complete():
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        gen_api_doc = importlib.import_module("gen_api_doc")
    finally:
        sys.path.remove(str(ROOT / "scripts"))
    expected = gen_api_doc.render()
    current = (ROOT / "docs" / "api.md").read_text(encoding="utf-8")
    assert current == expected, "docs/api.md is out of date: python scripts/gen_api_doc.py"
    missing = [
        name
        for name in petri_decide.__all__
        if name != "__version__" and f"### `{name}`" not in current
    ]
    assert not missing, missing
