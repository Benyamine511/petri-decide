"""Exécutant basé sur le framework Python **Pydantic AI** (extra ``[pydantic-ai]``).

Garanties appliquées :

* ``retries=0`` est imposé à l'agent : aucune nouvelle tentative cachée, toutes les
  reprises passent par le réseau (et donc par la preuve formelle) ;
* pour un modèle OpenAI ou compatible donné par son nom (``base_url``, préfixe
  ``openai:``), le client est construit par l'exécutant avec ``max_retries=0`` (pas de
  nouvelle tentative cachée du SDK) et **chaque requête HTTP envoyée est comptée**, même
  si elle échoue ;
* ``max_calls`` de la transition devient ``UsageLimits(request_limit=...)`` : un agent
  avec outils ne peut pas faire plus de requêtes au modèle que la borne prouvée ;
* une sortie non conforme à ``output_type`` lève :class:`ExecutionError`.

Avec un objet modèle (ou un autre fournisseur), l'exécutant ne contrôle pas le client :
il compte les requêtes rapportées par Pydantic AI (requêtes abouties, y compris quand
le run échoue ensuite) ; les nouvelles tentatives internes du SDK de ce fournisseur ne
sont ni désactivées ni comptées.

``timeout`` (60 s par défaut, ``None`` = aucune) est une **échéance totale** pour tout
l'appel (toutes les requêtes au modèle et les outils), comme pour ``OpenAICompatible`` ;
dépassée, elle lève :class:`ExecutionError` (« délai total dépassé »).

Réglages optionnels, absents par défaut : ``temperature``, ``max_tokens`` et
``settings`` (tout autre réglage ``ModelSettings`` de Pydantic AI : ``top_p``, ``seed``,
``extra_body``, ou ``timeout`` par requête HTTP). Un serveur injoignable lève aussi
:class:`ExecutionError`.

Le modèle peut tourner en local : passez ``base_url`` (Ollama, vLLM...) et le nom du
modèle, ou directement un objet modèle Pydantic AI.
"""

from __future__ import annotations

import asyncio
import importlib
import os
from collections.abc import Mapping, Sequence
from typing import Any

from ..errors import BudgetExceeded, ConfigError, ExecutionError
from .feedback import summarize_errors
from .http_errors import explain_http_error
from .secrets import Secret, missing_key_error
from .settings import DEFAULT_TIMEOUT, alias, check_generation_settings, check_timeout
from .task import TaskView

_OPENAI_PREFIXES = ("openai:", "openai-chat:")


def _openai_model_name(model: str) -> str | None:
    """Nom du modèle OpenAI (sans préfixe), ou ``None`` pour un autre fournisseur."""
    for prefix in _OPENAI_PREFIXES:
        if model.startswith(prefix):
            return model[len(prefix) :]
    return None if ":" in model else model


def _model_settings(
    temperature: float | None,
    max_tokens: int | None,
    settings: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    """Fusionne les réglages dédiés et ``settings`` ; ``None`` si rien n'est réglé."""
    check_generation_settings(temperature, max_tokens)
    if settings is not None and not isinstance(settings, Mapping):
        raise TypeError("settings doit être un dictionnaire de réglages Pydantic AI")
    merged = dict(settings or {})
    dedicated = {"temperature": temperature, "max_tokens": max_tokens}
    for name, value in dedicated.items():
        if value is None:
            continue
        if name in merged:
            raise ValueError(f"{name} est donné deux fois (paramètre et settings)")
        merged[name] = value
    return merged or None


class PydanticAIExecutor:
    """Exécute un ``pydantic_ai.Agent`` avec les garanties décrites dans le module.

    Clé d'API (modèle donné par son nom) : ``api_key``, ou ``api_key_env`` **relue à chaque
    appel** (rotation sans redémarrage), avec ou sans ``base_url``. Si la variable est
    absente ou vide au moment d'un appel, l'appel échoue (``ExecutionError``, message sans
    valeur) au lieu d'envoyer une clé de remplacement. Sans ``api_key`` ni
    ``api_key_env`` : avec ``base_url``, serveur local sans clé ; sans ``base_url``, la
    variable standard du fournisseur (``OPENAI_API_KEY``...), lue par Pydantic AI.

    Args:
        model: nom du modèle (``"qwen2.5:7b"``, ``"openai:gpt-4o"``…) ou objet modèle Pydantic AI.
        base_url: serveur compatible OpenAI (le modèle est alors construit avec la clé du moment).
        api_key: clé fixe (``str`` ou :class:`Secret`).
        api_key_env: variable d'environnement de la clé, relue à chaque appel.
        output_type: type de sortie de l'agent (classe Pydantic…) ; défaut ``str``.
        instructions: instructions (prompt système) de l'agent.
        tools: outils de l'agent (fonctions ou ``Tool`` de Pydantic AI).
        temperature: température (non envoyée si ``None``).
        max_tokens: limite de jetons générés (envoyée comme ``max_completion_tokens``).
        timeout: échéance **totale** de l'exécution en secondes (défaut 60 ; ``None`` : aucune).
        settings: autres réglages ``ModelSettings`` de Pydantic AI (``top_p``, ``seed``…) ; un
            réglage donné aussi en paramètre lève ``ValueError``.
        system: ancien nom de ``instructions`` (alias).
        output_model: ancien nom de ``output_type`` (alias).
    """

    def __init__(
        self,
        model: Any,
        *,
        base_url: str | None = None,
        api_key: str | Secret | None = None,
        api_key_env: str | None = None,
        output_type: Any = None,
        instructions: str | None = None,
        tools: Sequence[Any] = (),
        temperature: float | None = None,
        max_tokens: int | None = None,
        timeout: float | None = DEFAULT_TIMEOUT,
        settings: Mapping[str, Any] | None = None,
        system: str | None = None,
        output_model: Any = None,
    ) -> None:
        instructions = alias("instructions", instructions, "system", system)
        output_type = alias("output_type", output_type, "output_model", output_model)
        if output_type is None:
            output_type = str
        self.timeout = check_timeout(timeout)
        self.instructions = instructions
        self.model_settings = _model_settings(temperature, max_tokens, settings)
        pydantic_ai: Any = importlib.import_module("pydantic_ai")
        self._usage_limits = pydantic_ai.UsageLimits
        self._run_usage = importlib.import_module("pydantic_ai.usage").RunUsage
        exceptions: Any = importlib.import_module("pydantic_ai.exceptions")
        self._limit_error = exceptions.UsageLimitExceeded
        self._agent_errors = (exceptions.AgentRunError, exceptions.UserError)
        self._http_error = exceptions.ModelHTTPError
        self.model_name = model if isinstance(model, str) else type(model).__name__
        self.base_url = base_url
        self._api_key = Secret(api_key) if isinstance(api_key, str) and api_key else None
        if isinstance(api_key, Secret):
            self._api_key = api_key
        self._api_key_env = api_key_env or None
        has_key = self._api_key is not None or self._api_key_env is not None

        # Modèle construit par nous (à chaque appel, avec la clé du moment) ?
        self._openai_name: str | None = None
        if isinstance(model, str) and base_url:
            self._openai_name = model
        elif isinstance(model, str) and has_key:
            self._openai_name = _openai_model_name(model)
            if self._openai_name is None:
                raise ConfigError(
                    f"modèle {model!r} : api_key / api_key_env ne s'appliquent qu'aux modèles "
                    "OpenAI ou compatibles (préfixe 'openai:' ou base_url) ; pour un autre "
                    "fournisseur, définissez la variable d'environnement qu'il attend"
                )
        elif isinstance(model, str) and model.startswith(_OPENAI_PREFIXES):
            # Modèle OpenAI sans option de clé : variable standard, relue à chaque appel.
            self._openai_name = _openai_model_name(model)
            self._api_key_env = "OPENAI_API_KEY"
        elif has_key:
            raise ConfigError(
                "api_key / api_key_env ne s'appliquent qu'à un modèle donné par son nom ; "
                "un objet modèle Pydantic AI porte déjà sa propre configuration"
            )
        if self._openai_name is not None:
            self._openai: Any = importlib.import_module("openai")
            self._openai_models: Any = importlib.import_module("pydantic_ai.models.openai")
            self._providers: Any = importlib.import_module("pydantic_ai.providers.openai")
            # Modèle de référence de l'agent ; chaque appel le remplace par un modèle
            # construit avec la clé lue à ce moment-là (voir _call).
            model = self._build_model(self._openai.AsyncOpenAI(base_url=base_url, api_key="-"))
        self.output_type = output_type
        self._agent = pydantic_ai.Agent(
            model,
            output_type=output_type,
            instructions=instructions,
            retries=0,
            tools=list(tools),
        )

    def __repr__(self) -> str:
        return f"PydanticAIExecutor(model={self.model_name!r})"

    def describe(self) -> dict[str, Any]:
        """Description pour la provenance (sans secret)."""
        return {"type": "pydantic-ai", "model": self.model_name, "base_url": self.base_url}

    # -- clé et modèle ---------------------------------------------------------------

    def _current_key(self) -> str:
        """Clé à utiliser pour cet appel (variable relue maintenant)."""
        if self._api_key is not None:
            return self._api_key.reveal()
        if self._api_key_env is not None:
            value = os.environ.get(self._api_key_env)
            if not value:
                raise missing_key_error(self._api_key_env, self.model_name)
            return value
        return "none"  # serveur local (base_url) sans authentification

    def _build_model(self, client: Any) -> Any:
        provider = self._providers.OpenAIProvider(openai_client=client)
        return self._openai_models.OpenAIChatModel(self._openai_name, provider=provider)

    # -- exécution -------------------------------------------------------------------

    def __call__(self, task: TaskView) -> Any:
        """Lance l'agent dans la limite de ``max_calls`` requêtes au modèle."""
        if task.max_calls < 1:
            raise BudgetExceeded("max_calls = 0 : aucun appel au modèle autorisé")
        prompt = task.text
        if task.errors:
            # Les échecs précédents aident le modèle à se corriger ; résumé borné et
            # nettoyé (jamais le corps brut d'une erreur de serveur).
            prompt += "\n\nTentatives précédentes en échec :\n" + summarize_errors(task.errors)
        limits = self._usage_limits(request_limit=task.max_calls)
        usage = self._run_usage()
        sent = _Sent()
        try:
            result = asyncio.run(self._within_deadline(prompt, limits, usage, sent))
        except TimeoutError:
            self._record(task, usage, sent, failing=True)
            raise ExecutionError(
                f"délai total dépassé ({self.timeout:g} s) en attendant le modèle "
                f"{self.model_name!r}"
            ) from None
        except self._limit_error as exc:
            self._record(task, usage, sent, failing=True)
            raise BudgetExceeded(f"limite de requêtes atteinte : {exc}") from None
        except self._agent_errors as exc:
            self._record(task, usage, sent, failing=True)
            status = getattr(exc, "status_code", None)
            if isinstance(exc, self._http_error) and isinstance(status, int):
                key_env = self._api_key_env or ("api_key" if self._api_key is not None else None)
                raise ExecutionError(
                    explain_http_error(
                        status, url=self.base_url, model=self.model_name, key_env=key_env
                    )
                ) from None
            raise ExecutionError(f"{type(exc).__name__}: {exc}") from None
        except BaseException:
            self._record(task, usage, sent, failing=True)
            raise
        self._record(task, usage, sent, failing=False)
        return result.output

    def _record(self, task: TaskView, usage: Any, sent: _Sent, *, failing: bool) -> None:
        """Compte les requêtes réellement envoyées (HTTP) ou, à défaut, rapportées."""
        n = sent.count if self._openai_name is not None else int(usage.requests)
        try:
            task.record(n)
        except BudgetExceeded:
            if not failing:
                raise

    async def _within_deadline(self, prompt: str, limits: Any, usage: Any, sent: _Sent) -> Any:
        """Appel complet (toutes requêtes et outils compris) dans l'échéance ``timeout``."""
        if self.timeout is None:
            return await self._call(prompt, limits, usage, sent)
        return await asyncio.wait_for(self._call(prompt, limits, usage, sent), self.timeout)

    async def _call(self, prompt: str, limits: Any, usage: Any, sent: _Sent) -> Any:
        if self._openai_name is None:
            return await self._agent.run(
                prompt, usage_limits=limits, usage=usage, model_settings=self.model_settings
            )
        key = self._current_key()

        async def count(request: Any) -> None:  # noqa: ARG001 (signature du hook httpx)
            sent.count += 1

        # Client neuf à chaque appel (clé du moment), sans nouvelle tentative cachée du
        # SDK, avec un compteur de requêtes HTTP ; fermé à la fin de l'appel.
        http_client = self._openai.DefaultAsyncHttpxClient(event_hooks={"request": [count]})
        async with self._openai.AsyncOpenAI(
            base_url=self.base_url, api_key=key, max_retries=0, http_client=http_client
        ) as client:
            try:
                return await self._agent.run(
                    prompt,
                    model=self._build_model(client),
                    usage_limits=limits,
                    usage=usage,
                    model_settings=self.model_settings,
                )
            except Exception as exc:
                network = self._network_error(exc)
                if network is None:
                    raise
                raise network from None

    def _network_error(self, exc: BaseException) -> ExecutionError | None:
        """Traduit un délai dépassé ou un serveur injoignable en message clair.

        L'erreur du SDK peut être enveloppée par Pydantic AI ; ``None`` pour toute autre
        erreur.
        """
        seen: BaseException | None = exc
        for _ in range(4):
            if seen is None:
                return None
            if isinstance(seen, self._openai.APITimeoutError):
                limit = (self.model_settings or {}).get("timeout")
                detail = f" ({limit:g} s)" if isinstance(limit, int | float) else ""
                return ExecutionError(f"délai dépassé{detail} en attendant le modèle")
            if isinstance(seen, self._openai.APIConnectionError):
                return ExecutionError(f"serveur injoignable ({self.base_url or 'API OpenAI'})")
            seen = seen.__cause__
        return None


class _Sent:
    """Compteur de requêtes HTTP envoyées pendant un appel."""

    __slots__ = ("count",)

    def __init__(self) -> None:
        self.count = 0
