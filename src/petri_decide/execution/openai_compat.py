"""Exécutant pour tout serveur exposant ``/chat/completions`` au format OpenAI.

Aucune dépendance (``urllib``). Fonctionne en local (Ollama, vLLM, TGI, LM Studio)
comme avec un fournisseur distant (OpenAI, Mistral, Groq...). Avec ``output_type``
(un ``BaseModel`` Pydantic, extra ``[pydantic]``), la réponse est validée et un
échec de validation lève :class:`~petri_decide.errors.ExecutionError` : le réseau
décide alors de la suite (``on_failure``, nouvelle tentative dans le budget...).

Une exécution = **un** appel au modèle, compté dans ``max_calls``. Il n'y a aucune
nouvelle tentative cachée : toutes les reprises passent par le réseau, donc par la preuve.

Réglages optionnels (défauts inchangés) : ``temperature`` (0.0 ; ``None`` = ne pas
l'envoyer, pour les modèles qui la refusent), ``max_tokens`` (``None`` = pas de limite
envoyée) et ``settings`` (champs ajoutés tels quels à la requête : ``top_p``,
``seed``...).

``timeout`` est une **échéance totale** (connexion, envoi, attente et lecture de la
réponse) : un serveur qui envoie sa réponse au goutte-à-goutte ne retient pas
l'exécution au-delà. La réponse est aussi bornée en taille (``max_response_bytes``).
"""

from __future__ import annotations

import contextlib
import json
import re
import threading
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from typing import Any

from ..errors import ExecutionError
from .feedback import summarize_errors
from .http_errors import explain_http_error
from .secrets import Secret, redact, require_secret
from .settings import DEFAULT_TIMEOUT, alias, check_generation_settings, check_timeout
from .task import TaskView

_FENCE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.DOTALL)

Opener = Callable[..., Any]

DEFAULT_MAX_RESPONSE_BYTES = 10 * 1024 * 1024
_RESERVED_BODY = frozenset(
    {"model", "messages", "temperature", "max_tokens", "response_format", "stream"}
)
_CHUNK = 64 * 1024


class _TooLarge(Exception):
    pass


class _Cancelled(Exception):
    pass


def extract_json(content: str) -> str:
    """Isole l'objet JSON d'une réponse (retire les balises ``` et le texte autour).

    Args:
        content: texte de la réponse du modèle.
    """
    fenced = _FENCE.match(content)
    if fenced:
        content = fenced.group(1)
    start, end = content.find("{"), content.rfind("}")
    if start == -1 or end < start:
        raise ExecutionError("la réponse ne contient pas d'objet JSON")
    return content[start : end + 1]


class OpenAICompatible:
    """Appelle un modèle via l'API ``chat/completions`` compatible OpenAI.

    Args:
        model: nom du modèle chez le fournisseur (``"mistral-small-latest"``…).
        base_url: adresse du serveur compatible OpenAI, avec ``/v1`` (défaut : Ollama local).
        api_key: clé fixe (``str`` ou :class:`Secret`) ; préférez ``api_key_env``.
        api_key_env: variable d'environnement de la clé, relue à chaque appel ; absente ou
            vide : ``ExecutionError`` sans rien envoyer. Sans clé : serveur sans authentification.
        instructions: prompt système.
        output_type: classe ``pydantic.BaseModel`` ; la réponse JSON est validée contre elle.
        temperature: température envoyée (défaut ``0.0`` ; ``None`` : non envoyée).
        max_tokens: limite de jetons générés (non envoyée si ``None``).
        settings: champs ajoutés tels quels à la requête (``top_p``, ``seed``…) ; ne peuvent
            pas redéfinir ``model``, ``messages``, ``temperature``, ``max_tokens``,
            ``response_format`` ni ``stream``.
        timeout: échéance **totale** de l'appel en secondes (défaut 60 ; ``None`` : aucune).
        json_mode: envoie ``response_format: {"type": "json_object"}``.
        headers: en-têtes HTTP supplémentaires.
        opener: remplaçant de ``urllib.request.urlopen`` (tests, proxy maison).
        max_response_bytes: taille maximale de la réponse (défaut 10 Mio).
        system: ancien nom de ``instructions`` (alias).
        output_model: ancien nom de ``output_type`` (alias).
        extra_body: ancien nom de ``settings`` (alias). Donner un nom et son alias lève
            ``ValueError``.
    """

    def __init__(
        self,
        model: str,
        *,
        base_url: str = "http://localhost:11434/v1",
        api_key: str | Secret | None = None,
        api_key_env: str | None = None,
        instructions: str | None = None,
        output_type: type[Any] | None = None,
        temperature: float | None = 0.0,
        max_tokens: int | None = None,
        settings: Mapping[str, Any] | None = None,
        timeout: float | None = DEFAULT_TIMEOUT,
        json_mode: bool = False,
        headers: Mapping[str, str] | None = None,
        opener: Opener | None = None,
        max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
        system: str | None = None,
        output_model: type[Any] | None = None,
        extra_body: Mapping[str, Any] | None = None,
    ) -> None:
        instructions = alias("instructions", instructions, "system", system)
        output_type = alias("output_type", output_type, "output_model", output_model)
        extra_body = alias("settings", settings, "extra_body", extra_body)
        if output_type is not None and not hasattr(output_type, "model_validate_json"):
            raise TypeError("output_type doit être une classe pydantic.BaseModel")
        timeout = check_timeout(timeout)
        if extra_body is not None and not isinstance(extra_body, Mapping):
            raise TypeError("settings doit être un dictionnaire de champs de requête")
        if max_response_bytes < 1:
            raise ValueError("max_response_bytes doit être >= 1")
        check_generation_settings(temperature, max_tokens)
        reserved = sorted(set(extra_body or {}) & _RESERVED_BODY)
        if reserved:
            raise ValueError(
                f"settings (extra_body) ne peut pas redéfinir {reserved} : utilisez les "
                "paramètres dédiés"
            )
        self.model = model
        self.base_url = base_url.rstrip("/")
        self._api_key = Secret(api_key) if isinstance(api_key, str) and api_key else api_key
        self._api_key_env = api_key_env
        self.instructions = instructions
        self.output_type = output_type
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.settings = dict(extra_body or {})
        self.timeout = timeout
        self.json_mode = json_mode
        self._headers = dict(headers or {})
        self._opener: Opener = opener or urllib.request.urlopen
        self.max_response_bytes = max_response_bytes

    # Anciens noms (alias en lecture) : system, output_model, extra_body.
    @property
    def system(self) -> str | None:
        """Alias de :attr:`instructions` (nom antérieur à 0.4)."""
        return self.instructions

    @property
    def output_model(self) -> type[Any] | None:
        """Alias de :attr:`output_type` (nom antérieur à 0.4)."""
        return self.output_type

    @property
    def extra_body(self) -> dict[str, Any]:
        """Alias de :attr:`settings` (ancien nom, conservé)."""
        return self.settings

    def _key_env_name(self) -> str | None:
        if self._api_key_env:
            return self._api_key_env
        return "api_key" if self._api_key is not None else None

    def __repr__(self) -> str:
        return f"OpenAICompatible(model={self.model!r}, base_url={self.base_url!r})"

    def describe(self) -> dict[str, Any]:
        """Description pour la provenance (sans secret)."""
        return {"type": "openai", "model": self.model, "base_url": self.base_url}

    def _messages(self, task: TaskView) -> list[dict[str, str]]:
        system = self.instructions or ""
        if self.output_type is not None:
            schema = json.dumps(self.output_type.model_json_schema(), ensure_ascii=False)
            instruction = "Réponds uniquement par un objet JSON valide conforme à ce schéma :\n"
            # Paragraphe séparé du prompt système de l'utilisateur (en 0.3.0, le
            # lstrip() collait les deux : « …bref.Réponds uniquement… »).
            system = "\n\n".join(part for part in (system.rstrip(), instruction + schema) if part)
        user = task.text
        if task.errors:
            # Les échecs précédents aident le modèle à se corriger ; résumé borné et
            # nettoyé (jamais le corps brut d'une erreur de serveur).
            user += "\n\nTentatives précédentes en échec :\n" + summarize_errors(task.errors)
        messages = [{"role": "system", "content": system}] if system else []
        messages.append({"role": "user", "content": user})
        return messages

    def _read(self, response: Any, cancelled: threading.Event) -> bytes:
        headers = getattr(response, "headers", None)
        length = headers.get("Content-Length") if headers is not None else None
        if length is not None and str(length).isdigit() and int(length) > self.max_response_bytes:
            raise _TooLarge
        read = getattr(response, "read1", None) or response.read
        chunks: list[bytes] = []
        size = 0
        while True:
            if cancelled.is_set():
                raise _Cancelled
            chunk = read(_CHUNK)
            if not chunk:
                return b"".join(chunks)
            size += len(chunk)
            if size > self.max_response_bytes:
                raise _TooLarge
            chunks.append(chunk)

    def _send(self, request: urllib.request.Request, key: Secret | None) -> bytes:
        """Envoie la requête et lit la réponse dans l'échéance totale ``timeout``."""
        outcome: dict[str, Any] = {}
        cancelled = threading.Event()
        opened: list[Any] = []

        def work() -> None:
            try:
                with self._opener(request, timeout=self.timeout) as response:
                    opened.append(response)
                    outcome["body"] = self._read(response, cancelled)
            except BaseException as exc:  # noqa: BLE001 (relevée dans le thread appelant)
                outcome["error"] = exc

        worker = threading.Thread(target=work, name="petri-openai-call", daemon=True)
        worker.start()
        if self.timeout is None:
            worker.join()
        else:
            worker.join(self.timeout)
        if worker.is_alive():
            cancelled.set()
            for response in opened:  # interrompt une lecture en cours si possible
                with contextlib.suppress(Exception):
                    response.close()
            raise ExecutionError(
                f"délai total dépassé ({self.timeout:g} s) en attendant {self.base_url}"
            )
        error = outcome.get("error")
        if error is None:
            return bytes(outcome["body"])
        if isinstance(error, _TooLarge):
            raise ExecutionError(
                f"réponse trop volumineuse (plus de {self.max_response_bytes} octets) "
                f"depuis {self.base_url}"
            )
        if isinstance(error, urllib.error.HTTPError):
            raise ExecutionError(
                explain_http_error(
                    error.code, url=self.base_url, model=self.model, key_env=self._key_env_name()
                )
            )
        if _is_timeout(error):
            # The socket timeout can fire just as join() returns: same message as above.
            raise ExecutionError(
                f"délai total dépassé ({self.timeout:g} s) en attendant {self.base_url}"
            )
        if isinstance(error, urllib.error.URLError | TimeoutError | OSError):
            reason = redact(str(getattr(error, "reason", error)), key)
            raise ExecutionError(f"serveur injoignable ({type(error).__name__}: {reason})")
        raise error

    def __call__(self, task: TaskView) -> Any:
        """Un appel au modèle ; renvoie le texte ou l'objet ``output_type`` validé."""
        # Clé lue avant de compter l'appel : une variable déclarée mais absente lève une
        # erreur claire sans rien envoyer (ni requête anonyme, ni appel compté).
        key = require_secret(self._api_key, self._api_key_env, self.model)
        task.charge(1)
        payload: dict[str, Any] = {**self.settings, "model": self.model}
        payload["messages"] = self._messages(task)
        if self.temperature is not None:
            payload["temperature"] = self.temperature
        if self.max_tokens is not None:
            payload["max_tokens"] = self.max_tokens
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
        raw = self._send(request, key)
        try:
            body = json.loads(raw.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise ExecutionError("réponse du serveur non JSON") from None

        try:
            content = body["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            raise ExecutionError("réponse sans choices[0].message.content") from None
        if not isinstance(content, str):
            raise ExecutionError("contenu de réponse non textuel")
        if self.output_type is None:
            return content

        try:
            return self.output_type.model_validate_json(extract_json(content))
        except ExecutionError:
            raise
        except Exception as exc:  # noqa: BLE001 (pydantic.ValidationError, pydantic facultatif)
            errors = getattr(exc, "errors", None)
            detail = "; ".join(
                f"{'.'.join(str(p) for p in e.get('loc', ()))}: {e.get('msg', '')}"
                for e in (errors() if callable(errors) else [])
            )
            raise ExecutionError(
                f"sortie non conforme à {self.output_type.__name__} : {detail}"
            ) from None


def _is_timeout(error: BaseException) -> bool:
    """True for a socket timeout, raw or wrapped in ``URLError``."""
    reason = getattr(error, "reason", None) if isinstance(error, urllib.error.URLError) else error
    return isinstance(reason, TimeoutError)
