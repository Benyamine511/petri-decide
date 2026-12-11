"""Starter project (``petri-decide init DIRECTORY``).

Four variants, all proven by ``verify`` as soon as they are generated:

* ``no-llm``: keyword router and ``echo`` executors, no dependency (``sans-llm``, the
  0.4 name, is still accepted);
* ``openai``: the ``llm`` executor calls an OpenAI-compatible server (Scaleway, OpenAI,
  Mistral, Ollama: only ``base_url``, ``model`` and ``api_key_env`` change);
* ``strands-decider``: routing by a local Strands Decider 2B (decision model, pinned by
  commit and sha256), the recommended model router since 0.8.0;
* ``gliner``: routing by a local GLiNER2 (legacy, kept for existing projects).

No key is ever written: ``.env.example`` only contains variable names.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from importlib import resources
from pathlib import Path

from .errors import ConfigError

__all__ = [
    "PROVIDERS",
    "TEMPLATES",
    "TEMPLATE_ALIASES",
    "Provider",
    "render_project",
    "render_workflow",
    "template_name",
    "write_project",
]

TEMPLATES = ("no-llm", "openai", "strands-decider", "gliner")
TEMPLATE_ALIASES: Mapping[str, str] = {"sans-llm": "no-llm"}
"""Former template names, still accepted (``sans-llm`` was the 0.4 name of ``no-llm``)."""


@dataclass(frozen=True)
class Provider:
    """OpenAI-compatible server: only these three settings differ."""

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
            "Scaleway IAM key (Scaleway console > IAM > API keys)",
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
            "no key: local server (ollama pull qwen2.5:7b)",
        ),
    )
}

_ROUTER_BLOCK = """  # Prototype without dependency; in production, a local decision model:
  #   router: {type: strands-decider}    # Strands Decider 2B, pinned by commit and sha256
  # After changing the router, recalibrate tau on your own requests:
  #   petri-decide calibrate workflow.yaml labeled.jsonl --target-accuracy 0.9
  router: {type: keyword, weight: 3.0, ambiguity: [soit, "ou bien"]}
"""
_LLM_BLOCK = """  # In production, for example:
  #   llm: {type: openai, model: "qwen2.5:7b", base_url: "http://localhost:11434/v1"}
  llm: {type: echo}
"""
_HEADER = "# petri-decide reference workflow.\n"
_CHECK_LINE = "# Check it with:  petri-decide verify workflow.yaml"


def template_name(template: str) -> str:
    """Canonical template name (``sans-llm`` → ``no-llm``); raises ``ConfigError`` if unknown."""
    name = TEMPLATE_ALIASES.get(template, template)
    if name not in TEMPLATES:
        raise ConfigError(f"unknown template {template!r} (expected: {', '.join(TEMPLATES)})")
    return name


def _template(name: str) -> str:
    return resources.files("petri_decide").joinpath("templates", name).read_text("utf-8")


def _replace(text: str, old: str, new: str) -> str:
    if old not in text:  # guard: the reference template has changed
        raise RuntimeError(f"unexpected workflow template: {old.strip()[:60]!r} not found")
    return text.replace(old, new, 1)


def _llm_block(provider: Provider) -> str:
    key = (
        f"    api_key_env: {provider.api_key_env}     # name of the variable, never the key\n"
        if provider.api_key_env
        else "    # no key: local server\n"
    )
    return (
        f"  # OpenAI-compatible LLM ({provider.name}): only base_url, model and api_key_env\n"
        "  # change from one provider to another (see docs/executors.md).\n"
        "  llm:\n"
        "    type: openai\n"
        f"    base_url: {provider.base_url}\n"
        f"    model: {provider.model}\n"
        f"{key}"
        '    instructions: "Answer in the language of the request, concisely, with reasons."\n'
        "    timeout: 60                      # seconds, total deadline per call\n"
    )


def render_workflow(template: str = "no-llm", provider: str | None = None) -> str:
    """Text of the ``workflow.yaml`` of the requested variant."""
    template = template_name(template)
    if provider is not None and provider not in PROVIDERS:
        raise ConfigError(f"unknown provider {provider!r} (expected: {', '.join(PROVIDERS)})")
    if template == "openai" and provider is None:
        provider = "scaleway"
    text = _template("workflow.yaml")
    if (template, provider) != ("no-llm", None):
        variant = template + (f", {provider}" if provider else "")
        text = _replace(text, _HEADER, f"# petri-decide workflow (starter project: {variant}).\n")
    if provider is not None:
        text = _replace(text, _LLM_BLOCK, _llm_block(PROVIDERS[provider]))
        text = _replace(
            text,
            _CHECK_LINE,
            "# The llm executor calls a real model: set the key (see .env.example), then:\n"
            "#   petri-decide doctor workflow.yaml",
        )
    if template == "strands-decider":
        text = _replace(
            text,
            _ROUTER_BLOCK,
            '  # Local Strands Decider 2B (pip install "petri-decide[strands-decider]"): a\n'
            "  # decision model (Qwen3.5-2B torso + LoRA + pointer head, Apache-2.0); checkpoint\n"
            "  # and base weights pinned by commit and sha256, downloaded once (about 4.8 GB).\n"
            "  # Preload it with: petri-decide doctor workflow.yaml --load-models\n"
            "  # Recalibrate tau on your own requests:\n"
            "  #   petri-decide calibrate workflow.yaml labeled.jsonl --target-accuracy 0.9\n"
            "  router: {type: strands-decider}\n",
        )
    if template == "gliner":
        text = _replace(
            text,
            _ROUTER_BLOCK,
            "  # Legacy since 0.8.0: GLiNER2 is kept for existing projects; the recommended\n"
            "  # local model router is strands-decider (petri-decide init --template\n"
            "  # strands-decider).\n"
            '  # Local GLiNER2 (pip install "petri-decide[gliner]"); model downloaded once,\n'
            "  # preload it with: petri-decide doctor workflow.yaml --load-models\n"
            "  router: {type: gliner, model: fastino/GLiNER2.5-multi-Decide}\n"
            '  # Without PyTorch: ONNX export (pip install "petri-decide[onnx]"):\n'
            "  #   router: {type: gliner-onnx, export_dir: path/to/export}\n",
        )
        text = _replace(
            text,
            "  tau: 0.6\n",
            "  # Starting point measured with GLiNER (docs/calibration.md); recalibrate:\n"
            "  #   petri-decide calibrate workflow.yaml labeled.jsonl --target-accuracy 0.9\n"
            "  tau: 0.4\n",
        )
    return text


def _env_example(provider: Provider | None) -> str:
    lines = [
        "# Copy this file to .env and fill it in; never commit .env.",
        "# petri-decide reads environment variables, not the file itself:",
        "#   bash/zsh   : set -a; . ./.env; set +a",
        "#   PowerShell : Get-Content .env | ForEach-Object { if ($_ -match '^([^#=]+)=(.*)$')"
        ' { Set-Item "env:$($Matches[1])" $Matches[2] } }',
        "",
    ]
    if provider is not None and provider.api_key_env:
        lines += [
            f"# Key of the model {provider.model}: {provider.signup}",
            f"{provider.api_key_env}=",
            "",
        ]
    lines += [
        "# Audit key (production): signs the audit chain (HMAC). At least 16 characters,",
        '# for example: python -c "import secrets; print(secrets.token_urlsafe(32))"',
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
    if template == "strands-decider":
        install = "petri-decide[strands-decider]"
    key_step = ""
    if provider is not None and provider.api_key_env:
        key_step = (
            f"cp .env.example .env              # then fill in {provider.api_key_env}\n"
            "set -a; . ./.env; set +a           # load the variables (bash/zsh)\n"
        )
    llm = (
        f"The `llm` executor calls `{provider.model}` ({provider.name}, `{provider.base_url}`)."
        if provider is not None
        else "The executors are `echo`: replace them with your functions or an LLM."
    )
    router = {
        "gliner": "Routing uses a local GLiNER2 (legacy; starting `tau: 0.4`, to recalibrate).",
        "strands-decider": (
            "Routing uses a local Strands Decider 2B, a decision model pinned by commit and "
            "sha256 (`tau: 0.6` is not measured for it: calibrate on your requests)."
        ),
    }.get(template, "Routing uses keywords (prototype without dependency).")
    return f"""# petri-decide project ({template})

{router} {llm}
The example requests and labeled sets are in French, like the reference workflow: replace
them with requests in your own language before calibrating.

```bash
pip install "{install}"
{key_step}petri-decide doctor workflow.yaml     # diagnosis: extras, keys, workflow proof
petri-decide verify workflow.yaml     # formal proof + check examples
petri-decide try workflow.yaml "Compare les offres A et B"
petri-decide run workflow.yaml requests.jsonl --out results.jsonl --allow-approve-all  # trial
petri-decide calibrate workflow.yaml labeled.jsonl --target-accuracy 0.9
```

In Python:

```python
import petri_decide

workflow = petri_decide.load("workflow.yaml")
print(workflow.run("Compare les offres A et B et recommande la meilleure.").final_state)
```

| File | Role |
|---|---|
| `workflow.yaml` | net, routing, executors, reviewers (commented) |
| `requests.jsonl` | example requests for `run` |
| `labeled.jsonl`, `labeled_eval.jsonl` | disjoint labeled sets for `calibrate` |
| `.env.example` | names of the variables to set (no value) |

`--allow-approve-all` acknowledges the automatic approval of the trial (`approve_all` in
`humans`): `run` refuses it without the flag. Before production: replace `approve_all`
(humans) with a real review policy, set
`PETRI_AUDIT_KEY`, and calibrate `tau` on your own requests.
"""


def render_project(template: str = "no-llm", provider: str | None = None) -> dict[str, str]:
    """Files of the starter project: relative name → content."""
    template = template_name(template)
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
    template: str = "no-llm",
    provider: str | None = None,
    *,
    force: bool = False,
) -> list[Path]:
    """Write the project to ``directory``; refuses to overwrite a file without ``force``."""
    files = render_project(template, provider)
    root = Path(directory)
    existing = [name for name in files if (root / name).exists()]
    if existing and not force:
        raise ConfigError(
            f"{root} already contains {', '.join(existing)} (--force to overwrite these files)"
        )
    root.mkdir(parents=True, exist_ok=True)
    written = []
    for name, content in files.items():
        path = root / name
        path.write_text(content, encoding="utf-8", newline="\n")
        written.append(path)
    return written
