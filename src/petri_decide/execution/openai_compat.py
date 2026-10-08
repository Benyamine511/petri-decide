"""Exécutant pour tout serveur exposant ``/chat/completions`` au format OpenAI.

Aucune dépendance (``urllib``). Fonctionne en local (Ollama, vLLM, TGI, LM Studio)
comme avec un fournisseur distant (OpenAI, Mistral, Groq...). Avec ``output_model``
(un ``BaseModel`` Pydantic, extra ``[pydantic]``), la réponse est validée et un
échec de validation lève :class:`~petri_decide.errors.ExecutionError` : le réseau
décide alors de la suite (``on_failure``, nouvelle tentative dans le budget...).

Une exécution = **un** appel au modèle, compté dans ``max_calls``. Il n'y a aucune
nouvelle tentative cachée : toutes les reprises passent par le réseau, donc par la preuve.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from typing import Any

from ..errors import ExecutionError
from .secrets import Secret, redact, resolve_secret
from .task import TaskView

_FENCE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.DOTALL)

Opener = Callable[..., Any]


def extract_json(content: str) -> str:
    """Isole l'objet JSON d'une réponse (retire les balises ``` et le texte autour)."""
    fenced = _FENCE.match(content)
    if fenced:
        content = fenced.group(1)
    start, end = content.find("{"), content.rfind("}")
    if start == -1 or end < start:
        raise ExecutionError("la réponse ne contient pas d'objet JSON")
    return content[start : end + 1]


class OpenAICompatible:
    """Appelle un modèle via l'API ``chat/completions`` compatible OpenAI."""

    def __init__(
        self,
        model: str,
        *,
        base_url: str = "http://localhost:11434/v1",
        api_key: str | Secret | None = None,
        api_key_env: str | None = None,
        system: str | None = None,
        output_model: type[Any] | None = None,
        temperature: float = 0.0,
        timeout: float = 60.0,
        json_mode: bool = False,
        headers: Mapping[str, str] | None = None,
        opener: Opener | None = None,
    ) -> None:
        if output_model is not None and not hasattr(output_model, "model_validate_json"):
            raise TypeError("output_model doit être une classe pydantic.BaseModel")
        self.model = model
        self.base_url = base_url.rstrip("/")
        self._api_key = Secret(api_key) if isinstance(api_key, str) and api_key else api_key
        self._api_key_env = api_key_env
        self.system = system
        self.output_model = output_model
        self.temperature = temperature
        self.timeout = timeout
        self.json_mode = json_mode
        self._headers = dict(headers or {})
        self._opener: Opener = opener or urllib.request.urlopen

    def __repr__(self) -> str:
        return f"OpenAICompatible(model={self.model!r}, base_url={self.base_url!r})"

    def describe(self) -> dict[str, Any]:
        """Description pour la provenance (sans secret)."""
        return {"type": "openai", "model": self.model, "base_url": self.base_url}

    def _messages(self, task: TaskView) -> list[dict[str, str]]:
        system = self.system or ""
        if self.output_model is not None:
            schema = json.dumps(self.output_model.model_json_schema(), ensure_ascii=False)
            system += (
                "\n\nRéponds uniquement par un objet JSON valide conforme à ce schéma :\n" + schema
            ).lstrip()
        user = task.text
        if task.errors:
            # Renvoyer les échecs précédents aide le modèle à se corriger à la tentative suivante.
            user += "\n\nTentatives précédentes en échec :\n" + "\n".join(
                f"- {e}" for e in task.errors
            )
        messages = [{"role": "system", "content": system}] if system else []
        messages.append({"role": "user", "content": user})
        return messages

    def __call__(self, task: TaskView) -> Any:
        """Un appel au modèle ; renvoie le texte ou l'objet ``output_model`` validé."""
        task.charge(1)
        key = resolve_secret(self._api_key, self._api_key_env)
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": self._messages(task),
            "temperature": self.temperature,
        }
        if self.json_mode:
            payload["response_format"] = {"type": "json_object"}
        headers = {"Content-Type": "application/json", **self._headers}
        if key is not None:
            headers["Authorization"] = f"Bearer {key.reveal()}"
        request = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with self._opener(request, timeout=self.timeout) as response:
                body = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise ExecutionError(f"HTTP {exc.code} depuis {self.base_url}") from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            reason = redact(str(getattr(exc, "reason", exc)), key)
            raise ExecutionError(f"serveur injoignable ({type(exc).__name__}: {reason})") from None
        except json.JSONDecodeError:
            raise ExecutionError("réponse du serveur non JSON") from None

        try:
            content = body["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            raise ExecutionError("réponse sans choices[0].message.content") from None
        if not isinstance(content, str):
            raise ExecutionError("contenu de réponse non textuel")
        if self.output_model is None:
            return content

        try:
            return self.output_model.model_validate_json(extract_json(content))
        except ExecutionError:
            raise
        except Exception as exc:  # pydantic.ValidationError, sans dépendance obligatoire
            errors = getattr(exc, "errors", None)
            detail = "; ".join(
                f"{'.'.join(str(p) for p in e.get('loc', ()))}: {e.get('msg', '')}"
                for e in (errors() if callable(errors) else [])
            )
            raise ExecutionError(
                f"sortie non conforme à {self.output_model.__name__} : {detail}"
            ) from None
