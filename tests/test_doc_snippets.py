"""Les extraits de la documentation sont exécutés ou contrôlés par la suite.

Pour chaque bloc de code des pages Markdown (README, docs/, examples/, fichiers
communautaires) :

- ``python`` : exécuté tel quel dans un projet de départ (``petri-decide init
  mon-projet``, ``workflow.yaml`` copié à la racine, ``audit.jsonl`` produit par un run).
  Un bloc précédé de ``<!-- doc-test: fragment ... -->`` dépend de variables du contexte
  (``cfg``, une politique maison…) : il est seulement compilé, ses imports de
  ``petri_decide`` sont résolus, et tout nom de l'API publique qu'il utilise doit y être
  importé ;
- ``console`` : chaque commande ``$ petri-decide ...`` est exécutée (dans l'ordre de la
  page, dans un dossier vide) et les lignes affichées par la documentation doivent
  apparaître dans la sortie réelle, dans le même ordre (une ligne terminée par ``...``
  est comparée sur son début) ; ``doctor`` dépend de la machine et n'est qu'analysé ;
- ``bash`` : chaque ligne ``petri-decide ...`` est analysée par le parseur de la CLI ;
- ``yaml`` : analysé par ``yaml.safe_load`` ;
- liens relatifs : fichier existant et, pour ``#ancre``, titre existant (slug GitHub).

Les options de chaque sous-commande doivent aussi figurer dans le tableau de
``docs/cli.md``.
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
from helpers import ROOT
from petri_decide import cli

_COMMUNITY = ("CONTRIBUTING.md", "SECURITY.md", "CODE_OF_CONDUCT.md")
PAGES = [
    ROOT / "README.md",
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
# doctor décrit la machine (version de Python, extras, variables) : sortie non comparable.
_MACHINE_DEPENDENT = {"doctor"}


@dataclass(frozen=True)
class Block:
    """Un bloc de code d'une page."""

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
    # Aucune clé ni jeton n'est transmis aux extraits (audit non signé, pas de LLM).
    return {k: v for k, v in os.environ.items() if not k.endswith(("_KEY", "_TOKEN"))}


@pytest.fixture(scope="module")
def starter_project(tmp_path_factory: pytest.TempPathFactory) -> Path:
    base = tmp_path_factory.mktemp("doc-sandbox")
    env = _clean_env()
    with contextlib.chdir(base):
        assert cli.main(["init", "mon-projet"], out=io.StringIO(), err=io.StringIO()) == 0
    shutil.copy(base / "mon-projet" / "workflow.yaml", base / "workflow.yaml")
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
    assert proc.returncode == 0, f"{block.id} :\n{proc.stderr}"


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
                assert hasattr(module, alias.name), f"{block.id} : {node.module}.{alias.name}"
    used = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    public = set(petri_decide.__all__) - set(dir(builtins))
    missing = sorted((used & public) - _imported_names(tree))
    assert not missing, f"{block.id} : noms de petri_decide utilisés sans import : {missing}"


def _commands(block: Block) -> list[tuple[list[str], list[str]]]:
    """Commandes ``$ petri-decide`` d'un bloc console, avec les lignes affichées."""
    commands: list[tuple[list[str], list[str]]] = []
    for line in block.body.splitlines():
        if line.startswith("$ "):
            argv = shlex.split(line[2:])
            assert argv[0] == "petri-decide", f"{block.id} : {line}"
            commands.append((argv[1:], []))
        elif line.strip():
            assert commands, f"{block.id} : sortie sans commande"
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
                f"{where} : ligne documentée absente de la sortie réelle :\n{shown}\n"
                f"--- sortie réelle ---\n{actual}"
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
            assert code == 0, f"{block.id} : petri-decide {shlex.join(argv)}\n{output}"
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
            pytest.fail(f"{block.id} : {line}\n{err.getvalue()}")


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


@pytest.mark.parametrize("page", PAGES, ids=lambda p: str(p.relative_to(ROOT)))
def test_internal_links_and_anchors_exist(page: Path):
    text = _FENCE.sub("", page.read_text(encoding="utf-8"))
    for target in _LINK.findall(text):
        if target.startswith(("http://", "https://", "mailto:")):
            continue
        path_part, _, anchor = target.partition("#")
        destination = (page.parent / path_part).resolve() if path_part else page
        assert destination.exists(), f"{page.name} : lien cassé {target}"
        if anchor and destination.suffix == ".md":
            assert anchor in _anchors(destination), f"{page.name} : ancre absente {target}"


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
        assert rows, f"docs/cli.md : sous-commande {name} absente du tableau"
        for action in sub._actions:
            options = [o for o in action.option_strings if o.startswith("--") and o != "--help"]
            if options and not any(o in row for o in options for row in rows):
                missing.append(f"{name} {options[0]}")
    assert not missing, f"options absentes du tableau de docs/cli.md : {missing}"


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
    assert not missing, f"clés de configuration absentes de docs/configuration.md : {missing}"


def test_api_reference_is_up_to_date_and_complete():
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        gen_api_doc = importlib.import_module("gen_api_doc")
    finally:
        sys.path.remove(str(ROOT / "scripts"))
    expected = gen_api_doc.render()
    current = (ROOT / "docs" / "api.md").read_text(encoding="utf-8")
    assert current == expected, "docs/api.md n'est pas à jour : python scripts/gen_api_doc.py"
    missing = [
        name
        for name in petri_decide.__all__
        if name != "__version__" and f"### `{name}`" not in current
    ]
    assert not missing, missing
