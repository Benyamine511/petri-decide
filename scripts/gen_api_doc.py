"""Génère ``docs/api.md`` : la référence de l'API publique, tirée du code.

Usage::

    python scripts/gen_api_doc.py           # réécrit docs/api.md
    python scripts/gen_api_doc.py --check   # code 1 si docs/api.md n'est pas à jour

La page liste ``petri_decide.__all__`` puis les noms publics propres à chaque
sous-paquet, avec leur signature et le résumé de leur docstring. Les annotations sont
reprises telles qu'écrites dans le code (``from __future__ import annotations``) : la
page ne dépend pas de la version de Python. ``tests/test_doc_snippets.py`` vérifie
qu'elle est à jour.
"""

from __future__ import annotations

import importlib
import inspect
import re
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / "docs" / "api.md"
SUBPACKAGES = (
    "audit",
    "config",
    "execution",
    "human",
    "net",
    "persistence",
    "routing",
    "verify",
)

HEADER = """\
# Référence de l'API

<!-- Page générée par scripts/gen_api_doc.py : ne pas modifier à la main. -->

Tout ce qui est listé ici forme l'API **publique** ; les noms commençant par `_` sont
internes. Les changements de l'API publique sont consignés dans le
[CHANGELOG](../CHANGELOG.md). Chaque entrée reprend la signature et la première phrase
de la docstring : `help(petri_decide.Orchestrator)` (ou l'infobulle de votre éditeur)
donne la documentation complète, avec les paramètres (`Args:`) et souvent un exemple
exécutable.

Les guides expliquent comment combiner ces objets : [Démarrage](getting-started.md),
[Concepts](concepts.md), [Configuration](configuration.md).
"""


def _summary(obj: Any) -> str:
    doc = inspect.getdoc(obj) or ""
    paragraph = " ".join(doc.split("\n\n", 1)[0].split())
    paragraph = re.sub(r":\w+:`~?([^`]+)`", r"`\1`", paragraph)  # rôles Sphinx
    paragraph = re.sub(r"``([^`]+)``", r"`\1`", paragraph)  # littéraux reST
    return paragraph.replace("```", "`` ``` ``")


def _default(value: Any) -> str:
    if isinstance(value, (set, frozenset)):  # ordre d'itération variable d'un processus à l'autre
        return "{" + ", ".join(sorted(repr(item) for item in value)) + "}"
    text = repr(value)
    if " at 0x" in text:  # repr d'objet non déterministe
        return "…"
    return text


def _signature(obj: Any) -> str | None:
    if inspect.isclass(obj) and _kind(obj) == "protocole":
        return None
    if inspect.isclass(obj) and all("__init__" not in vars(c) for c in obj.__mro__[:-1]):
        return "()"
    target = obj.__init__ if inspect.isclass(obj) else obj
    try:
        signature = inspect.signature(target)
    except (TypeError, ValueError):
        return None
    parts: list[str] = []
    seen_keyword_only = False
    for param in signature.parameters.values():
        if inspect.isclass(obj) and param.name == "self":
            continue
        if param.kind is param.KEYWORD_ONLY and not seen_keyword_only:
            parts.append("*")
            seen_keyword_only = True
        if param.kind is param.VAR_POSITIONAL:
            seen_keyword_only = True
            text = f"*{param.name}"
        elif param.kind is param.VAR_KEYWORD:
            text = f"**{param.name}"
        else:
            text = param.name
        if param.annotation is not param.empty:
            annotation = param.annotation
            text += f": {annotation if isinstance(annotation, str) else _type(annotation)}"
        if param.default is not param.empty:
            text += f" = {_default(param.default)}"
        parts.append(text)
        if param.kind is param.POSITIONAL_ONLY:
            following = list(signature.parameters.values())
            index = following.index(param)
            if (
                index + 1 == len(following)
                or following[index + 1].kind is not param.POSITIONAL_ONLY
            ):
                parts.append("/")
    rendered = f"({', '.join(parts)})"
    if not inspect.isclass(obj) and signature.return_annotation is not signature.empty:
        returned = signature.return_annotation
        rendered += f" -> {returned if isinstance(returned, str) else _type(returned)}"
    return rendered


def _type(value: Any) -> str:
    return getattr(value, "__name__", repr(value))


def _kind(obj: Any) -> str:
    if inspect.isclass(obj):
        if issubclass(obj, BaseException):
            return "exception"
        if getattr(obj, "_is_protocol", False):
            return "protocole"
        return "classe"
    if callable(obj):
        return "fonction"
    return "constante"


def _entry(module: str, name: str, obj: Any) -> list[str]:
    lines = [f"### `{name}`", "", f"*{_kind(obj)}* — `{module}.{name}`", ""]
    original = getattr(obj, "__name__", name) if inspect.isclass(obj) else name
    if original != name:  # alias (same object under another name)
        return [*lines, f"Alias of `{original}` (the same class).", ""]
    signature = _signature(obj) if callable(obj) and _kind(obj) != "exception" else None
    if signature:
        lines += ["```text", f"{name}{signature}", "```", ""]
    summary = _summary(obj) if callable(obj) else ""
    if summary:
        lines += [summary, ""]
    elif isinstance(obj, Mapping):
        lines += [f"Clés : {', '.join(f'`{key}`' for key in sorted(obj))}", ""]
    elif not callable(obj):
        lines += [f"Valeur : `{_default(obj)}`", ""]
    return lines


def render() -> str:
    """Contenu attendu de ``docs/api.md``."""
    root = importlib.import_module("petri_decide")
    lines = [HEADER, "## `petri_decide`", ""]
    lines += [
        "Point d'entrée : tout ce qu'un utilisateur importe d'habitude "
        "(`from petri_decide import ...`).",
        "",
    ]
    exported = set(root.__all__)
    for name in sorted(root.__all__, key=str.casefold):
        if name == "__version__":
            continue
        lines += _entry("petri_decide", name, getattr(root, name))
    for sub in SUBPACKAGES:
        module = importlib.import_module(f"petri_decide.{sub}")
        own = [n for n in getattr(module, "__all__", ()) if n not in exported]
        if not own:
            continue
        lines += [f"## `petri_decide.{sub}`", "", _summary(module), ""]
        lines += ["Noms propres à ce sous-paquet (les autres sont repris par `petri_decide`).", ""]
        for name in sorted(own, key=str.casefold):
            lines += _entry(f"petri_decide.{sub}", name, getattr(module, name))
    return "\n".join(lines).rstrip("\n") + "\n"


def main(argv: list[str]) -> int:
    """Écrit la page, ou vérifie qu'elle est à jour avec ``--check``."""
    expected = render()
    if "--check" in argv:
        current = TARGET.read_text(encoding="utf-8") if TARGET.exists() else ""
        if current != expected:
            sys.stderr.write("docs/api.md n'est pas à jour : python scripts/gen_api_doc.py\n")
            return 1
        return 0
    TARGET.write_text(expected, encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
