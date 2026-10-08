# Exécutants

## Contrat

Un exécutant est un appelable `(TaskView) -> sortie` :

| L'exécutant… | Le réseau tire… |
|---|---|
| renvoie une valeur | la transition elle-même (succès) |
| renvoie `Outcome("nom", valeur)` | l'issue déclarée dans `outcomes` |
| lève `ExecutionError` (ou toute exception) | `on_failure` ; sans `on_failure` : `RunError` |

`TaskView` est **en lecture seule** : `text`, `data`, `output` (dernière sortie),
`outputs` (par transition), `errors` (échecs précédents), `run_id`, `transition`,
`max_calls`. Plusieurs exécutants peuvent tourner en parallèle : aucun ne peut modifier
l'état partagé. Pour écrire dans `task.data`, déclarez `store: cle` sur la transition.

La lecture seule est profonde : les dictionnaires et listes imbriqués sont des
`FrozenDict` / `FrozenList` (des `dict` / `list` ordinaires en lecture : `json.dumps`,
`isinstance`, itération fonctionnent), toute modification lève `TypeError`, et les autres
objets (modèles Pydantic…) sont des copies propres à l'exécution. Pour travailler sur
une copie modifiable : `copy.deepcopy(task.data["x"])`, `dict(...)` ou `list(...)`.

**Reprises et échecs précédents.** À une nouvelle tentative, `OpenAICompatible` et
`PydanticAIExecutor` ajoutent au prompt un **résumé** des échecs précédents
(`task.errors`) pour aider le modèle à se corriger : les 3 derniers seulement, une erreur
de serveur réduite à « erreur du serveur (HTTP 403) » (jamais le corps de la réponse ni
l'URL), caractères de contrôle retirés, 200 caractères au plus par ligne
(`petri_decide.execution.feedback.summarize_errors`, réutilisable dans vos exécutants).

## `max_calls` : la borne qui couvre les boucles internes

Chaque exécution a un budget d'appels de modèle (`max_calls`, défaut 1). `verify` en
déduit une borne prouvée sur tout le run, comparée à `net.max_calls`.

`net.max_calls` est **aussi appliqué à l'exécution** (utile si la preuve n'est pas
exigée, `require_verified=False`, ou après une reprise forcée) : chaque exécution reçoit
au plus ce qui reste du budget du run (`task.max_calls` peut donc être inférieur au
`max_calls` de la transition ; dans un lot parallèle, le reste est réparti dans l'ordre
du lot). Budget épuisé : l'exécutant **n'est pas appelé**, l'exécution échoue avec
`BudgetExceeded` et le réseau prend `on_failure`. Si un exécutant déclare après coup
plus d'appels que son budget (`task.record`), le run s'arrête (`RunError`).

Seuls les appels **comptés** entrent dans ces bornes : ceux des exécutants fournis, et
ceux qu'un exécutant maison déclare avec `task.charge()` / `task.record()`. Un appel de
modèle fait par du code maison sans le déclarer échappe à la borne.

- `OpenAICompatible` : exactement un appel par exécution ;
- `PydanticAIExecutor` : `UsageLimits(request_limit=max_calls)` ; un agent avec outils
  ne peut pas dépasser la borne. Pour un modèle OpenAI ou compatible donné par son nom
  (`base_url`, préfixe `openai:`), chaque requête HTTP envoyée est comptée, **même en cas
  d'échec**, et le SDK OpenAI n'a plus de nouvelles tentatives cachées (`max_retries=0`).
  Avec un objet modèle ou un autre fournisseur, ce sont les requêtes rapportées par
  Pydantic AI qui sont comptées (requêtes abouties) ; les nouvelles tentatives internes du
  SDK de ce fournisseur ne sont ni désactivées ni comptées ;
- exécutant maison : appelez `task.charge()` avant chaque appel de modèle, la borne est
  alors appliquée (`BudgetExceeded` au-delà) ; si vous ne pouvez compter qu'après coup,
  `task.record(n)` enregistre `n` appels déjà faits (même au-delà de la limite) puis lève
  `BudgetExceeded` si elle est dépassée. Mettez `max_calls: 0` pour du code pur.

## Aucune reprise cachée

Les reprises passent par le réseau (voir les budgets dans [Concepts](concepts.md)). Les
échecs précédents sont transmis : `task.errors`, et les exécutants fournis les ajoutent
au prompt pour que le modèle se corrige.

## Réglages communs aux deux exécutants LLM

`OpenAICompatible` et `PydanticAIExecutor` acceptent les **mêmes noms** (en Python comme
dans le YAML) :

| Réglage | Rôle | Défaut |
|---|---|---|
| `model`, `base_url` | modèle et serveur compatible OpenAI | — |
| `api_key_env` / `api_key` | variable relue à chaque appel / clé fixe | aucune clé |
| `instructions` | prompt système | aucun |
| `output_type` | classe Pydantic de la sortie (validée) | texte |
| `temperature`, `max_tokens` | génération | 0.0 / rien (OpenAI) ; rien (Pydantic AI) |
| `timeout` | **échéance totale** de l'appel, en secondes ; `None` = aucune | **60 s** |
| `settings` | autres champs (`top_p`, `seed`…) | aucun |

Anciens noms toujours acceptés (alias) : `system` (= `instructions`), `output_model`
(= `output_type`) et, pour `OpenAICompatible`, `extra_body` (= `settings`). Donner un nom
et son alias à la fois lève `ValueError` (`ConfigError` depuis le YAML).

Le `timeout` couvre tout l'appel : connexion, envoi, attente et lecture de la réponse
(et, pour un agent Pydantic AI, toutes ses requêtes et ses outils). Dépassé, il lève
`ExecutionError` (« délai total dépassé (60 s)… ») et le réseau prend `on_failure`.

### Erreurs HTTP expliquées

Les deux exécutants traduisent les réponses d'erreur courantes (message `ExecutionError`
commençant par `HTTP <code>`, sans clé ni corps de réponse) :

| Code | Message (extrait) | À vérifier |
|---|---|---|
| 401 | clé d'API refusée ; vérifiez la variable … | la clé, le fournisseur |
| 403 | accès refusé ; clé invalide (Scaleway répond 403, pas 401, à une clé invalide) ou sans droits sur le modèle … | clé, droits du projet |
| 404 | modèle … ou adresse introuvable | `model`, `base_url` (souvent `/v1`) |
| 400, 422 | requête refusée ; modèle inconnu ou réglage non pris en charge | `model`, `temperature`, `max_tokens`, `settings` |
| 429 | quota ou limite de débit atteint | patienter, `--concurrency`, quota |
| 5xx | erreur du serveur du fournisseur | réessayer plus tard |

> **Pas de délai global imposé par l'orchestrateur.** Un exécutant tourne dans un thread,
> qu'on ne peut pas interrompre de l'extérieur sans risquer de laisser un état
> incohérent : chaque exécutant borne lui-même sa durée (`timeout` ; pour vos fonctions
> Python, utilisez les délais de vos clients HTTP/SQL).

## LLM compatible OpenAI (local ou distant)

<!-- doc-test: fragment (variables du contexte : Analyse, modèle Pydantic de la réponse) -->
```python
from petri_decide import OpenAICompatible

OpenAICompatible(
    "qwen2.5:7b",
    base_url="http://localhost:11434/v1",  # Ollama, vLLM, TGI...
    output_type=Analyse,
    json_mode=True,
    api_key_env="MON_API_KEY",
)
```

Sans dépendance (`urllib`). Avec `output_type` (un `BaseModel` Pydantic), la réponse est
validée ; une sortie non conforme lève `ExecutionError` avec les champs fautifs. La
réponse est bornée à `max_response_bytes` (défaut 10 Mio, `ExecutionError` « réponse
trop volumineuse » au-delà).

Clé : `api_key_env="MA_VARIABLE"` est relue à chaque appel. Si la variable est absente
ou vide, l'appel échoue avec `ExecutionError` (« variable d'environnement MA_VARIABLE
absente ou vide : définissez-la… », jamais une valeur) **sans rien envoyer ni compter**,
comme avec `PydanticAIExecutor` ; dans un run, le réseau prend `on_failure`. Sans
`api_key_env` (serveur local), aucune clé n'est demandée.

`temperature=None` n'envoie pas de température (modèles qui la refusent) ; `max_tokens`
n'est envoyé que s'il est réglé ; `settings` ajoute des champs tels quels à la requête
mais ne peut pas redéfinir `model`, `messages`, `temperature`, `max_tokens`,
`response_format` ni `stream`.

## Pydantic AI

<!-- doc-test: fragment (variables du contexte : Analyse, mon_outil) -->
```python
from petri_decide import PydanticAIExecutor

PydanticAIExecutor(
    "qwen2.5:7b",
    base_url="http://localhost:11434/v1",
    output_type=Analyse,
    instructions="...",
    tools=[mon_outil],
)
```

`retries=0` est imposé à l'agent : toutes les reprises passent par le réseau. Un objet
modèle Pydantic AI peut aussi être passé directement. `settings` reçoit tout réglage
`ModelSettings` de Pydantic AI (`top_p`, `seed`, `extra_body`, ou `timeout` **par
requête** HTTP, en plus de l'échéance totale) ; un réglage donné à la fois en paramètre
et dans `settings` lève `ValueError`. Un serveur injoignable lève `ExecutionError`
(« serveur injoignable (URL) »). Pydantic AI envoie `max_tokens` sous le nom
`max_completion_tokens`.

Clé d'API d'un modèle donné par son nom :

- `api_key_env="MA_VARIABLE"` : la variable est **relue à chaque appel** (rotation sans
  redémarrage), avec `base_url` (serveur compatible OpenAI) ou sans (`"openai:gpt-4o"`,
  ou un nom sans préfixe : API OpenAI). Si elle est absente ou vide au moment d'un appel,
  l'appel échoue avec `ExecutionError` (« variable d'environnement MA_VARIABLE absente
  ou vide : définissez-la… », jamais la valeur) **sans rien envoyer** ; dans un run, le
  réseau prend la transition `on_failure`.
- `api_key=` : clé fixe (`str` ou `Secret`).
- ni l'un ni l'autre : avec `base_url`, serveur local sans authentification ; sans
  `base_url`, la variable standard du fournisseur (`OPENAI_API_KEY`…), lue par Pydantic AI.
- `api_key` / `api_key_env` avec un autre fournisseur (`"anthropic:..."`) ou avec un objet
  modèle : `ConfigError` au démarrage (en 0.3.0, l'option était ignorée en silence).

## Fonction Python

```yaml
executors:
  scoring: {type: python, callable: "mes_regles:score"}   # mes_regles.py à côté du YAML
```

## Secrets

- une clé n'apparaît jamais dans `repr`, les erreurs ou l'audit ;
- `api_key_env` est relu à chaque appel (rotation sans redémarrage) ;
- le modèle ne voit jamais la clé.

En secteur régulé, ne donnez **aucune** clé au processus : pointez `base_url` vers un
*credential broker* (proxy qui injecte la clé à la sortie, par exemple Infisical Agent
Vault ou une passerelle d'agents) et laissez `api_key_env` vide. C'est le modèle « proxy »
du brouillon IETF CB4A.
