# Premiers pas

Ce guide va du hello world à un projet qui appelle un vrai LLM, en une quinzaine de
minutes. Toutes les sorties montrées sont réelles.

## 1. Installer

```bash
python -m venv .venv && . .venv/bin/activate     # Windows : .venv\Scripts\activate
pip install petri-decide
petri-decide doctor                              # Python, extras, clé d'audit
```

## 2. Hello world

```python
from petri_decide import example_config, load

workflow = load(example_config())  # workflow de référence fourni, prouvé au chargement
result = workflow.run("Compare les offres A et B et recommande la meilleure.")
print(result.final_state, " > ".join(result.path))
```

```text
deployed route_llm > run_llm > approve
```

`load` a lu le workflow, **prouvé** qu'aucun run ne peut se bloquer ni boucler, puis le
run a suivi le chemin : routage vers `route_llm` (la demande ressemble à une
comparaison), exécution par `llm` (ici un simple `echo`), revue humaine (`approve_all`
dans le workflow de référence : essais seulement).

## 3. Créer son projet

```console
$ petri-decide init mon-projet
Project no-llm created in mon-projet:
  workflow.yaml
  requests.jsonl
  labeled.jsonl
  labeled_eval.jsonl
  .env.example
  README.md
  .gitignore
Next steps:
  1. petri-decide doctor mon-projet/workflow.yaml
  2. petri-decide verify mon-projet/workflow.yaml
  3. petri-decide run mon-projet/workflow.yaml mon-projet/requests.jsonl
```

`workflow.yaml` est commenté ligne à ligne : le **réseau** (places, transitions,
budgets), le **routage** (labels, seuil `tau`, détecteurs et contraintes), les
**exécutants** et les **relecteurs**. Vérifiez-le :

```console
$ petri-decide verify mon-projet/workflow.yaml
Verification: OK (15 states explored)
Proven: no deadlock, termination of every run, budgets conserved, at most 6 firing(s) and 2 executor call(s).
Reachable final states: deployed, rejected
⚠ run_simple has no on_failure: a failure of its executor will stop the run (RunError, outside the proof)
⚠ reviewer 'default': automatically approves every review (approve_all); ...
Control examples: 3/3 OK
```

Essayez le routage seul (aucune exécution), puis un lot de demandes :

```console
$ petri-decide try mon-projet/workflow.yaml "Compare les offres A et B"
point       : tri
label       : complexe
transition  : route_llm
score       : 0.909  (confident)
$ petri-decide run mon-projet/workflow.yaml mon-projet/requests.jsonl --out res.jsonl
3/3 runs finished → res.jsonl
```

## 4. Brancher son code

Un exécutant est une simple fonction qui reçoit une vue immuable de la tâche :

```python
import petri_decide
from petri_decide import ExecutionError, TaskView


def analyser(task: TaskView) -> str:
    task.charge(1)  # déclare un appel de modèle : la borne max_calls est appliquée
    if "urgent" in task.text:
        raise ExecutionError("hors périmètre")  # → transition on_failure si déclarée
    return f"analyse de : {task.text}"


workflow = petri_decide.load("mon-projet/workflow.yaml", executors={"llm": analyser})
print(workflow.run("Compare les offres A et B").output)
```

## 5. Appeler un vrai LLM

```bash
petri-decide init projet-llm --template openai --provider scaleway
cd projet-llm
cp .env.example .env            # renseignez SCW_SECRET_KEY (jamais commité : .gitignore)
set -a; . ./.env; set +a        # PowerShell : voir les instructions dans .env.example
petri-decide doctor workflow.yaml
petri-decide run workflow.yaml "Compare les offres A et B et recommande la meilleure."
```

Le workflow ne contient que le **nom** de la variable (`api_key_env: SCW_SECRET_KEY`).
Autres fournisseurs : `--provider openai`, `mistral` ou `ollama` (local, sans clé).
Exemple complet : [`examples/llm`](../examples/llm/).

## 6. Router avec GLiNER

```bash
pip install "petri-decide[gliner]"        # ou [onnx] avec un export ONNX, sans PyTorch
petri-decide init projet-gliner --template gliner
petri-decide doctor projet-gliner/workflow.yaml --load-models   # télécharge le modèle
petri-decide calibrate projet-gliner/workflow.yaml projet-gliner/labeled.jsonl --target-accuracy 0.9
```

Rédigez les descriptions des labels et choisissez `tau` avec le
[guide de calibration](calibration.md).

## Et ensuite

- passer en production : [Production](production.md) ;
- un message d'erreur incompris : [FAQ et dépannage](faq.md) ;
- toutes les clés de configuration : [Configuration](configuration.md).
