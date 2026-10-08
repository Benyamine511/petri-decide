# Contribuer à petri-decide

Merci de votre intérêt ! Ce guide décrit comment préparer une contribution qui passe
l'intégration continue du premier coup. Toute participation suit le
[code de conduite](CODE_OF_CONDUCT.md) ; une faille de sécurité se signale en privé
(voir [SECURITY.md](SECURITY.md)), jamais dans un ticket public.

## Installer l'environnement

Python 3.11 ou plus récent.

```bash
git clone <URL du dépôt> petri-decide && cd petri-decide
python -m venv .venv && . .venv/bin/activate       # Windows : .venv\Scripts\activate
pip install -e ".[dev]"                             # ajoutez [onnx] pour les tests ONNX
```

## Les contrôles (ceux de la CI)

```bash
ruff check .                # règles dans pyproject.toml (dont docstrings Google)
ruff format --check .       # y compris les blocs Python des pages Markdown
mypy                        # mode strict
pytest                      # PETRI_REAL_LLM=1 pour le test réel (clé requise)
```

La suite comprend les exemples des docstrings (`tests/test_docstring_examples.py`) et les
extraits de la documentation (`tests/test_doc_snippets.py`, voir plus bas). Avec
`pytest-xdist`, `pytest -n auto` la parallélise.

## Règles du projet

- **Une garantie documentée est un contrat.** Une modification qui change un
  comportement observable (sortie de la CLI, événement d'audit, format YAML, valeur par
  défaut, signature publique) s'accompagne d'un test, d'une entrée du
  [CHANGELOG](CHANGELOG.md) et, si un utilisateur doit agir, d'une note de migration
  (`docs/migration-*.md`).
- **Chaque correction a son test**, qui échoue sans la correction.
- **Des commits courts, un sujet par commit**, chacun avec la CI au vert.
- **Pas de secret** dans le code, les tests, les exemples ou les journaux : les clés
  sont lues dans des variables d'environnement (`api_key_env`), jamais affichées.
- Le cœur ne dépend que de PyYAML : toute autre dépendance va dans un extra
  (`pyproject.toml`) et s'importe à la demande, avec une `ConfigError` qui nomme l'extra
  à installer.

## Style du code et des docstrings

- Identifiants en anglais ; docstrings, messages d'erreur et documentation en
  **français** (langue actuelle de tout le projet).
- Docstrings au format **Google** : une phrase de résumé terminée par un point, puis
  `Args:`, `Returns:`, `Raises:` au besoin, et un `Example:` exécutable (doctest) pour
  les points d'entrée. Tout objet public (`__all__`) est documenté, avec tous ses
  paramètres.
- Types complets (`mypy --strict`) ; `from __future__ import annotations` en tête de
  chaque module qui définit du code (les `__init__.py` qui ne font que réexporter en sont
  dispensés).
- Une exception large (`except Exception`) n'est permise qu'avec sa justification :
  `# noqa: BLE001 (raison)`.

## Documentation

- Les pages sont dans `docs/` ; la référence de l'API (`docs/api.md`) est **générée** :
  après avoir modifié une signature, une docstring ou `__all__`, lancez
  `python scripts/gen_api_doc.py` (un test vérifie qu'elle est à jour).
- Les extraits sont testés : un bloc `python` doit s'exécuter tel quel dans un projet
  créé par `petri-decide init mon-projet` ; s'il dépend de variables du contexte
  (`cfg`, une politique maison…), précédez-le de
  `<!-- doc-test: fragment (variables du contexte : cfg) -->` : il sera alors compilé et
  ses imports vérifiés. Les sessions `console` (`$ petri-decide …`) sont rejouées et leur
  sortie comparée ; terminez une ligne par `...` pour ne comparer que son début.
- Toute nouvelle clé de configuration figure dans `docs/configuration.md`, toute
  nouvelle option de la CLI dans le tableau de `docs/cli.md` (deux tests le vérifient).
- Un chiffre cité dans la documentation (exactitude, latence…) vient d'une mesure
  reproductible : indiquez le jeu de données et les conditions.
