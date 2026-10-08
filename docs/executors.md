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

## LLM compatible OpenAI (local ou distant)

```python
OpenAICompatible(
    "qwen2.5:7b",
    base_url="http://localhost:11434/v1",  # Ollama, vLLM, TGI...
    output_model=Analyse,
    json_mode=True,
    api_key_env="MON_API_KEY",
)
```

Sans dépendance (`urllib`). Avec `output_model` (un `BaseModel` Pydantic), la réponse est
validée ; une sortie non conforme lève `ExecutionError` avec les champs fautifs.

`timeout` (défaut 60 s) est une **échéance totale** : connexion, envoi, attente et
lecture de la réponse compris. Un serveur lent ou qui répond au goutte-à-goutte fait
échouer l'appel (`ExecutionError` « délai total dépassé »), donc `on_failure`. La réponse
est bornée à `max_response_bytes` (défaut 10 Mio, `ExecutionError` « réponse trop
volumineuse » au-delà).

Clé : `api_key_env="MA_VARIABLE"` est relue à chaque appel. Si la variable est absente
ou vide, l'appel échoue avec `ExecutionError` (« variable d'environnement MA_VARIABLE
absente ou vide : définissez-la… », jamais une valeur) **sans rien envoyer ni compter**,
comme avec `PydanticAIExecutor` ; dans un run, le réseau prend `on_failure`. Sans
`api_key_env` (serveur local), aucune clé n'est demandée.

Réglages de génération, optionnels (défauts inchangés) : `temperature` (0.0 par défaut ;
`None` = ne pas l'envoyer, pour les modèles qui la refusent), `max_tokens` (aucune limite
envoyée par défaut) et `extra_body` (champs ajoutés tels quels : `top_p`, `seed`…). Une
valeur invalide lève `ValueError` dès la construction (`ConfigError` depuis le YAML) ;
`extra_body` ne peut pas redéfinir `model`, `messages`, `temperature`, `max_tokens`,
`response_format` ni `stream`.

> **Pas de délai global imposé par l'orchestrateur.** Un exécutant tourne dans un thread,
> qu'on ne peut pas interrompre de l'extérieur sans risquer de laisser un état
> incohérent : chaque exécutant borne lui-même sa durée (`timeout` ici ; pour vos
> fonctions Python, utilisez les délais de vos clients HTTP/SQL). `PydanticAIExecutor`
> accepte `settings={"timeout": ...}` (voir plus bas).

## Pydantic AI

```python
PydanticAIExecutor(
    "qwen2.5:7b",
    base_url="http://localhost:11434/v1",
    output_type=Analyse,
    instructions="...",
    tools=[mon_outil],
)
```

`retries=0` est imposé à l'agent : toutes les reprises passent par le réseau. Un objet
modèle Pydantic AI peut aussi être passé directement.

Réglages optionnels, tous absents par défaut (comportement inchangé) : `temperature`,
`max_tokens`, `timeout` (secondes, par requête au modèle) et `settings` (tout autre
réglage `ModelSettings` de Pydantic AI : `top_p`, `seed`, `extra_body`…) :

```python
PydanticAIExecutor("openai:gpt-4o-mini", api_key_env="OPENAI_API_KEY",
                   timeout=30, settings={"seed": 1})
```

Un même réglage donné deux fois (`timeout=` et `settings={"timeout": …}`) lève
`ValueError`. Pour un modèle OpenAI ou compatible donné par son nom, un délai dépassé
lève `ExecutionError` (« délai dépassé (30 s) en attendant le modèle ») et un serveur
injoignable `ExecutionError` (« serveur injoignable (URL) ») : le réseau prend
`on_failure`. Pydantic AI envoie `max_tokens` sous le nom `max_completion_tokens`.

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
  modèle : `ConfigError` au démarrage (avant 0.3.1, l'option était ignorée en silence).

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
