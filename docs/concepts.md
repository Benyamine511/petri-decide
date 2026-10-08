# Concepts

## Principe

Un workflow est un **réseau de Petri** : des places (états), des jetons (où en est le
travail) et des transitions (ce qui peut se passer). Le réseau est le *squelette* du
système : il fixe ce qui peut arriver, dans quel ordre, avec quelles validations. Les
parties non déterministes (routeur, LLM, humains) n'en sont que des issues possibles.

Comme le moteur et le vérificateur utilisent **la même fonction de pas**
(`petri_decide.net.engine`), ce qui est prouvé est exactement ce qui est exécuté.

## Rôles des transitions

Le rôle est déduit de la configuration :

| Rôle | Reconnu par | Qui choisit |
|---|---|---|
| `route` | référencée par un label, `fallback` ou `error` d'un point de décision | la porte de ce point |
| `execute` | a une clé `executor` | l'exécutant : succès, issue typée ou échec |
| `alternative` | référencée par `on_failure` ou `outcomes` | jamais seule : c'est une issue |
| `approve` / `reject` | a `human: approve` ou `human: reject` | la politique de son `reviewer` |
| `plain` | tout le reste | le moteur, par priorité puis ordre de déclaration |

Une issue (`alternative`, `reject`) a toujours le **même `pre`** que la transition dont
elle est l'issue : elle consomme les mêmes jetons.

## Règle d'un pas

1. Si la place source d'un point de décision est marquée, ce point décide (points pris
   dans l'ordre de déclaration). Si la route choisie n'est pas franchissable (budget
   épuisé), la décision retombe sur `fallback`.
2. Sinon, la transition choisissable de plus haute `priority` (puis la première
   déclarée) est tirée. Si c'est un exécutant, les autres exécutants franchissables
   **indépendants** (aucune place d'entrée commune) sont tirés dans le même lot, en
   parallèle. Leurs résultats sont appliqués dans l'ordre du lot : `priority`
   décroissante, puis ordre de déclaration (le dernier appliqué fournit `task.output`).
   Deux exécutants d'un même lot ne peuvent pas écrire la même clé `store` : `verify`
   le signale (violation `store_conflict`), donc l'orchestrateur refuse de démarrer.
   Quand le conflit est **certain** d'après la seule structure (entrées exclusives
   produites d'un coup par une même transition, ou présentes dès le départ), il est
   refusé dès le chargement (`ConfigError`), même avec `require_verified=False`.
3. Si rien n'est franchissable, le run est terminé. Il doit alors rester exactement un
   jeton terminal et aucun jeton hors des places de budget.

## Les trois issues d'un exécutant

<!-- doc-test: fragment (variables du contexte : PLAFOND, banque_disponible) -->
```python
from petri_decide import ExecutionError, Outcome, TaskView


def payer(task: TaskView):
    if task.data["montant"] > PLAFOND:
        return Outcome("plafond", {"montant": task.data["montant"]})  # décision métier
    if not banque_disponible():
        raise ExecutionError("banque indisponible")  # échec technique
    return {"virement": task.data["montant"]}  # succès
```

```yaml
pay_claim:     {pre: {pay: 1}, post: {paid: 1}, executor: payment,
                outcomes: {plafond: over_limit}, on_failure: payment_error}
over_limit:    {pre: {pay: 1}, post: {manager_review: 1}}
payment_error: {pre: {pay: 1}, post: {manager_review: 1}}
```

## Budgets et reprises

Les reprises ne sont jamais cachées dans un exécutant : elles passent par le réseau,
donc par la preuve. Un budget est une paire de places dont la somme est constante :

```yaml
budgets: [{pool: budget_llm, used: used_llm}]
relaunch: {pre: {retry: 1, budget_llm: 1}, post: {llm: 1, used_llm: 1}, priority: 1}
give_up:  {pre: {retry: 1}, post: {review: 1}}
```

## Fan-out et fan-in

Une transition dont le `post` marque plusieurs places ouvre des branches parallèles ; une
transition dont le `pre` exige plusieurs places les referme. Pour chaque combinaison
d'échecs possible, il faut une branche dégradée : sinon `verify` signale un blocage et
donne le chemin témoin (voir `examples/claims/claims.yaml`).
