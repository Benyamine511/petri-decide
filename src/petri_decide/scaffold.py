"""Projet de départ (``petri-decide init DOSSIER``).

Trois variantes, toutes prouvées par ``verify`` dès la génération :

* ``sans-llm`` : routeur par mots-clés et exécutants ``echo``, aucune dépendance ;
* ``openai`` : l'exécutant ``llm`` appelle un serveur compatible OpenAI (Scaleway,
  OpenAI, Mistral, Ollama : seuls ``base_url``, ``model`` et ``api_key_env`` changent) ;
* ``gliner`` : routage par GLiNER2 local (``tau`` de départ mesuré), avec ou sans LLM.

Aucune clé n'est jamais écrite : ``.env.example`` ne contient que des noms de variables.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from importlib import resources
from pathlib import Path

from .errors import ConfigError

TEMPLATES = ("sans-llm", "openai", "gliner")


@dataclass(frozen=True)
class Provider:
    """Serveur compatible OpenAI : seuls ces trois réglages diffèrent."""

    name: str
    base_url: str
    model: str
    api_key_env: str | None
    signup: str


PROVIDERS: Mapping[str, Provider] = {
    p.name: p
    for p in (
        Provider(
            "scaleway",
            "https://api.scaleway.ai/v1",
            "mistral-small-3.2-24b-instruct-2506",
            "SCW_SECRET_KEY",
            "clé IAM Scaleway (console Scaleway > IAM > Clés API)",
        ),
        Provider(
            "openai",
            "https://api.openai.com/v1",
            "gpt-4o-mini",
            "OPENAI_API_KEY",
            "https://platform.openai.com/api-keys",
        ),
        Provider(
            "mistral",
            "https://api.mistral.ai/v1",
            "mistral-small-latest",
            "MISTRAL_API_KEY",
            "https://console.mistral.ai/api-keys",
        ),
        Provider(
            "ollama",
            "http://localhost:11434/v1",
            "qwen2.5:7b",
            None,
            "aucune clé : serveur local (ollama pull qwen2.5:7b)",
        ),
    )
}

_ROUTER_BLOCK = """  # Prototype sans dépendance ; en production :
  #   router: {type: gliner, model: fastino/GLiNER2.5-multi-Decide, threads: 4}
  # Avec GLiNER, la probabilité du meilleur label dépasse rarement 0.6 : recalibrez tau
  #   petri-decide calibrate workflow.yaml labeled.jsonl --target-accuracy 0.9
  router: {type: keyword, weight: 3.0, ambiguity: [soit, "ou bien"]}
"""
_LLM_BLOCK = """  # En production, par exemple :
  #   llm: {type: openai, model: "qwen2.5:7b", base_url: "http://localhost:11434/v1"}
  llm: {type: echo}
"""


def _template(name: str) -> str:
    return resources.files("petri_decide").joinpath("templates", name).read_text("utf-8")


def _replace(text: str, old: str, new: str) -> str:
    if old not in text:  # garde-fou : le modèle de référence a changé
        raise RuntimeError(f"modèle de workflow inattendu : {old.strip()[:60]!r} introuvable")
    return text.replace(old, new, 1)


def _llm_block(provider: Provider) -> str:
    key = (
        f"    api_key_env: {provider.api_key_env}     # nom de la variable, jamais la clé\n"
        if provider.api_key_env
        else "    # pas de clé : serveur local\n"
    )
    return (
        f"  # LLM compatible OpenAI ({provider.name}) : seuls base_url, model et api_key_env\n"
        "  # changent d'un fournisseur à l'autre (voir docs/executors.md).\n"
        "  llm:\n"
        "    type: openai\n"
        f"    base_url: {provider.base_url}\n"
        f"    model: {provider.model}\n"
        f"{key}"
        '    instructions: "Réponds en français, de façon concise et argumentée."\n'
        "    timeout: 60                      # secondes, délai total par appel\n"
    )


def render_workflow(template: str = "sans-llm", provider: str | None = None) -> str:
    """Texte du ``workflow.yaml`` de la variante demandée."""
    if template not in TEMPLATES:
        raise ConfigError(f"modèle {template!r} inconnu (attendu : {', '.join(TEMPLATES)})")
    if provider is not None and provider not in PROVIDERS:
        raise ConfigError(f"fournisseur {provider!r} inconnu (attendu : {', '.join(PROVIDERS)})")
    if template == "openai" and provider is None:
        provider = "scaleway"
    text = _template("workflow.yaml")
    if (template, provider) != ("sans-llm", None):
        variant = template + (f", {provider}" if provider else "")
        text = _replace(
            text,
            "# Workflow de référence petri-decide.\n",
            f"# Workflow petri-decide (projet de départ : {variant}).\n",
        )
    if provider is not None:
        text = _replace(text, _LLM_BLOCK, _llm_block(PROVIDERS[provider]))
        text = _replace(
            text,
            "# ou rejetée. Vérifiez-le avec :  petri-decide verify workflow.yaml",
            "# ou rejetée. L'exécutant llm appelle un vrai modèle : définissez la clé (voir\n"
            "# .env.example), puis :  petri-decide doctor workflow.yaml",
        )
    if template == "gliner":
        text = _replace(
            text,
            _ROUTER_BLOCK,
            '  # GLiNER2 local (pip install "petri-decide[gliner]") ; modèle téléchargé une fois,\n'
            "  # préchargez-le avec : petri-decide doctor workflow.yaml --load-models\n"
            "  router: {type: gliner, model: fastino/GLiNER2.5-multi-Decide}\n"
            '  # Sans PyTorch : export ONNX (pip install "petri-decide[onnx]") :\n'
            "  #   router: {type: gliner-onnx, export_dir: chemin/vers/export}\n",
        )
        text = _replace(
            text,
            "  tau: 0.6\n",
            "  # Point de départ mesuré avec GLiNER (docs/calibration.md) ; recalibrez :\n"
            "  #   petri-decide calibrate workflow.yaml labeled.jsonl --target-accuracy 0.9\n"
            "  tau: 0.4\n",
        )
    return text


def _env_example(provider: Provider | None) -> str:
    lines = [
        "# Copiez ce fichier en .env et complétez-le ; ne commitez jamais .env.",
        "# petri-decide lit les variables d'environnement, pas le fichier lui-même :",
        "#   bash/zsh   : set -a; . ./.env; set +a",
        "#   PowerShell : Get-Content .env | ForEach-Object { if ($_ -match '^([^#=]+)=(.*)$')"
        ' { Set-Item "env:$($Matches[1])" $Matches[2] } }',
        "",
    ]
    if provider is not None and provider.api_key_env:
        lines += [
            f"# Clé du modèle {provider.model} : {provider.signup}",
            f"{provider.api_key_env}=",
            "",
        ]
    lines += [
        "# Clé d'audit (production) : signe la chaîne d'audit (HMAC). 16 caractères au moins,",
        '# par exemple : python -c "import secrets; print(secrets.token_urlsafe(32))"',
        "PETRI_AUDIT_KEY=",
    ]
    return "\n".join(lines) + "\n"


_REQUESTS = """{"id": "d1", "text": "Résume ce paragraphe en deux phrases."}
{"id": "d2", "text": "Compare les offres A et B et recommande la meilleure."}
{"id": "d3", "text": "Bonjour"}
"""

_GITIGNORE = """.env
checkpoints/
audit*.jsonl
results*.jsonl
results*.csv
__pycache__/
"""


def _readme(template: str, provider: Provider | None) -> str:
    install = "petri-decide"
    if template == "gliner":
        install = "petri-decide[gliner]"
    key_step = ""
    if provider is not None and provider.api_key_env:
        key_step = (
            f"cp .env.example .env              # puis renseignez {provider.api_key_env}\n"
            "set -a; . ./.env; set +a           # charge les variables (bash/zsh)\n"
        )
    llm = (
        f"L'exécutant `llm` appelle `{provider.model}` ({provider.name}, `{provider.base_url}`)."
        if provider is not None
        else "Les exécutants sont des `echo` : remplacez-les par vos fonctions ou un LLM."
    )
    router = (
        "Le routage utilise GLiNER2 en local (`tau: 0.4` de départ, à recalibrer)."
        if template == "gliner"
        else "Le routage utilise des mots-clés (prototype sans dépendance)."
    )
    return f"""# Projet petri-decide ({template})

{router} {llm}

```bash
pip install "{install}"
{key_step}petri-decide doctor workflow.yaml     # diagnostic : extras, clés, preuve du workflow
petri-decide verify workflow.yaml     # preuve formelle + exemples de contrôle
petri-decide try workflow.yaml "Compare les offres A et B"
petri-decide run workflow.yaml requests.jsonl --out results.jsonl
petri-decide calibrate workflow.yaml labeled.jsonl --target-accuracy 0.9
```

En Python :

```python
import petri_decide

workflow = petri_decide.load("workflow.yaml")
print(workflow.run("Compare les offres A et B et recommande la meilleure.").final_state)
```

| Fichier | Rôle |
|---|---|
| `workflow.yaml` | réseau, routage, exécutants, relecteurs (commenté) |
| `requests.jsonl` | demandes d'exemple pour `run` |
| `labeled.jsonl`, `labeled_eval.jsonl` | jeux étiquetés disjoints pour `calibrate` |
| `.env.example` | noms des variables à définir (aucune valeur) |

Avant la production : remplacez `approve_all` (humans) par une vraie politique de revue,
définissez `PETRI_AUDIT_KEY`, et calibrez `tau` sur vos propres demandes.
"""


def render_project(template: str = "sans-llm", provider: str | None = None) -> dict[str, str]:
    """Fichiers du projet de départ : nom relatif → contenu."""
    workflow = render_workflow(template, provider)
    if template == "openai" and provider is None:
        provider = "scaleway"
    chosen = PROVIDERS[provider] if provider is not None else None
    return {
        "workflow.yaml": workflow,
        "requests.jsonl": _REQUESTS,
        "labeled.jsonl": _template("project/labeled.jsonl"),
        "labeled_eval.jsonl": _template("project/labeled_eval.jsonl"),
        ".env.example": _env_example(chosen),
        "README.md": _readme(template, chosen),
        ".gitignore": _GITIGNORE,
    }


def write_project(
    directory: str | Path,
    template: str = "sans-llm",
    provider: str | None = None,
    *,
    force: bool = False,
) -> list[Path]:
    """Écrit le projet dans ``directory`` ; refuse d'écraser un fichier sans ``force``."""
    files = render_project(template, provider)
    root = Path(directory)
    existing = [name for name in files if (root / name).exists()]
    if existing and not force:
        raise ConfigError(
            f"{root} contient déjà {', '.join(existing)} (--force pour écraser ces fichiers)"
        )
    root.mkdir(parents=True, exist_ok=True)
    written = []
    for name, content in files.items():
        path = root / name
        path.write_text(content, encoding="utf-8", newline="\n")
        written.append(path)
    return written
