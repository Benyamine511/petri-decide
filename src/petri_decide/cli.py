"""Interface en ligne de commande ``petri-decide``.

Commandes :

* ``init [FICHIER]`` : écrit le workflow de référence à personnaliser ;
* ``verify CONFIG`` : preuve formelle + exemples de contrôle (code 1 en cas d'échec) ;
* ``try CONFIG TEXTE`` : montre la décision de routage, sans rien exécuter ;
* ``run CONFIG ENTRÉE`` : exécute un texte ou un fichier JSON Lines ;
* ``resume CONFIG RUN_ID --checkpoints DOSSIER`` : reprend un run interrompu ;
* ``calibrate CONFIG ÉTIQUETÉS`` : balayage de ``tau`` ou calibration conforme ;
* ``fit-bias CONFIG TEXTS`` : per-label bias fitted on unlabeled texts (``bias`` key) ;
* ``audit-verify FICHIER`` : vérifie la chaîne d'un fichier d'audit JSON Lines ;
* ``purge DOSSIER --older-than 30d`` : supprime les checkpoints des runs terminés.

Codes de sortie : 0 succès, 1 vérification en échec (preuve ou audit altéré),
2 erreur d'utilisation ou de configuration.
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any, TextIO

from ._version import __version__
from .audit.chain import DEFAULT_AUDIT_KEY_ENV, verify_audit
from .audit.sinks import JsonlAuditSink
from .doctor import diagnose, render
from .errors import CheckpointError, PetriDecideError
from .orchestrator import Orchestrator, Result
from .persistence.store import FileCheckpointStore, check_run_id, parse_duration
from .routing.calibration import (
    MIN_RELIABLE_ROUTED,
    calibrate_conformal,
    evaluate_gate,
    fit_label_bias,
    fit_temperature,
    load_labeled,
    load_texts,
    recommend_tau,
    shared_examples,
    sweep_tau,
    usable_count,
)
from .scaffold import PROVIDERS, TEMPLATES, render_workflow, write_project


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="petri-decide", description="Orchestration d'agents vérifiable par réseau de Petri."
    )
    parser.add_argument("--version", action="version", version=f"petri-decide {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    init = sub.add_parser(
        "init",
        help="crée un projet de départ (DOSSIER) ou écrit le workflow de référence (FICHIER.yaml)",
    )
    init.add_argument(
        "path",
        nargs="?",
        help="dossier du projet, ou fichier .yaml/.yml (défaut : workflow.yaml)",
    )
    init.add_argument(
        "--template",
        choices=TEMPLATES,
        help="sans-llm (défaut), openai (LLM compatible OpenAI) ou gliner (routage GLiNER2)",
    )
    init.add_argument(
        "--provider",
        choices=sorted(PROVIDERS),
        help="serveur du LLM : scaleway (défaut de --template openai), openai, mistral, ollama",
    )
    init.add_argument("--force", action="store_true", help="écrase les fichiers existants")

    verify = sub.add_parser("verify", help="preuve formelle et exemples de contrôle")
    verify.add_argument("config")
    verify.add_argument("--no-smoke", action="store_true", help="ignore les exemples de contrôle")
    verify.add_argument("--json", action="store_true", help="rapport en JSON")

    trial = sub.add_parser("try", help="décision de routage sans exécution")
    trial.add_argument("config")
    trial.add_argument("text")
    trial.add_argument("--point", help="point de décision (le premier par défaut)")

    run = sub.add_parser("run", help="exécute un texte ou un fichier JSON Lines")
    run.add_argument("config")
    run.add_argument("input", help="texte, ou fichier .jsonl de lignes {text, data?, id?}")
    run.add_argument("--out", help="fichier de résultats .jsonl ou .csv (sinon : sortie standard)")
    run.add_argument("--concurrency", type=int, default=4)
    run.add_argument("--audit", help="fichier d'audit JSON Lines")
    run.add_argument("--checkpoints", help="dossier de checkpoints (reprise après crash)")
    run.add_argument(
        "--retention",
        help="supprime les checkpoints des runs terminés plus vieux que 30d, 12h... "
        "(avec --checkpoints)",
    )
    run.add_argument(
        "--allow-approve-all",
        action="store_true",
        help="accepte d'approuver automatiquement les revues d'un relecteur non configuré "
        "(essais seulement)",
    )

    resume = sub.add_parser("resume", help="reprend un run interrompu")
    resume.add_argument("config")
    resume.add_argument("run_id")
    resume.add_argument("--checkpoints", required=True)
    resume.add_argument("--audit")
    resume.add_argument("--force", action="store_true", help="accepte une configuration modifiée")
    resume.add_argument("--retention", help="comme pour run : 30d, 12h...")
    resume.add_argument("--allow-approve-all", action="store_true", help="comme pour run")

    calibrate = sub.add_parser("calibrate", help="balayage de tau ou calibration conforme")
    calibrate.add_argument("config")
    calibrate.add_argument("labeled", help="fichier .jsonl de lignes {text, label}")
    calibrate.add_argument("--point", help="point de décision (le premier par défaut)")
    calibrate.add_argument("--conformal", action="store_true", help="calibration conforme")
    calibrate.add_argument(
        "--alpha", type=float, default=0.1, help="risque visé (couverture 1 - alpha)"
    )
    calibrate.add_argument("--mode", choices=["mondrian", "global"], default="mondrian")
    calibrate.add_argument("--out", default="conformal.json", help="fichier de calibration écrit")
    calibrate.add_argument("--eval", help="jeu séparé pour mesurer la couverture réelle")
    calibrate.add_argument(
        "--target-accuracy",
        type=_fraction,
        help="exactitude visée sur la part routée (0.9 ou 90) : recommande un tau",
    )
    calibrate.add_argument(
        "--fit-temperature",
        action="store_true",
        help="temperature minimizing the negative log-likelihood (value for the temperature key)",
    )
    calibrate.add_argument("--json", action="store_true", help="résultat en JSON")

    fit_bias = sub.add_parser(
        "fit-bias", help="per-label bias correction fitted on unlabeled texts"
    )
    fit_bias.add_argument("config")
    fit_bias.add_argument("texts", help=".jsonl file of {text} lines (labels are ignored)")
    fit_bias.add_argument("--point", help="decision point (the first one by default)")
    fit_bias.add_argument("--out", default="label_bias.json", help="bias file written")
    fit_bias.add_argument("--json", action="store_true", help="result as JSON")

    audit_verify = sub.add_parser(
        "audit-verify", help="vérifie l'intégrité d'un fichier d'audit (chaînage, signatures)"
    )
    audit_verify.add_argument("file", help="fichier d'audit JSON Lines")
    audit_verify.add_argument(
        "--key-env",
        default=DEFAULT_AUDIT_KEY_ENV,
        help=f"variable contenant la clé d'audit (défaut : {DEFAULT_AUDIT_KEY_ENV})",
    )
    audit_verify.add_argument(
        "--allow-incomplete", action="store_true", help="accepte des runs non terminés"
    )
    audit_verify.add_argument("--json", action="store_true", help="rapport en JSON")

    purge = sub.add_parser("purge", help="supprime les vieux checkpoints de runs terminés")
    purge.add_argument("checkpoints", help="dossier de checkpoints")
    purge.add_argument(
        "--older-than",
        required=True,
        help="âge minimal : 30d, 12h, 45m, 3600s ou un nombre de secondes ; 0 : tous",
    )
    purge.add_argument(
        "--all",
        action="store_true",
        help="inclut les runs non terminés (ils ne pourront plus être repris)",
    )
    purge.add_argument("--json", action="store_true", help="résultat en JSON")

    doctor = sub.add_parser(
        "doctor", help="diagnostic : Python, extras, clés (sans valeur), workflow, modèles"
    )
    doctor.add_argument("config", nargs="?", help="workflow à contrôler (facultatif)")
    doctor.add_argument("--json", action="store_true", help="rapport en JSON")
    doctor.add_argument(
        "--load-models", action="store_true", help="charge réellement les modèles GLiNER"
    )
    doctor.add_argument(
        "--compare-quantized",
        action="store_true",
        help="gliner-onnx: compare the fp32 and INT8 models on the point examples",
    )
    return parser


def _fraction(text: str) -> float:
    """``0.9``, ``90`` ou ``90%`` → 0.9 (argparse)."""
    try:
        value = float(text.strip().rstrip("%"))
    except ValueError:
        raise argparse.ArgumentTypeError(f"nombre attendu : {text!r}") from None
    if value > 1:
        value /= 100
    if not 0 < value <= 1:
        raise argparse.ArgumentTypeError(f"exactitude hors de ]0, 1] : {text!r}")
    return value


def _cmd_init(args: argparse.Namespace, out: TextIO) -> int:
    template = args.template or "sans-llm"
    single_file = (args.path is None and args.template is None and args.provider is None) or (
        args.path is not None and args.path.endswith((".yaml", ".yml"))
    )
    if single_file:
        target = Path(args.path or "workflow.yaml")
        if target.exists() and not args.force:
            raise PetriDecideError(f"{target} existe déjà (--force pour écraser)")
        target.write_text(render_workflow(template, args.provider), encoding="utf-8", newline="\n")
        print(f"Écrit : {target}\nÉtape suivante : petri-decide verify {target}", file=out)
        return 0
    directory = Path(args.path or ".")
    written = write_project(directory, template, args.provider, force=args.force)
    provider = args.provider or ("scaleway" if template == "openai" else None)
    variant = template + (f", {provider}" if provider else "")
    print(f"Projet {variant} créé dans {directory} :", file=out)
    for path in written:
        print(f"  {path.name}", file=out)
    workflow = directory / "workflow.yaml"
    steps = []
    key_env = PROVIDERS[provider].api_key_env if provider else None
    if key_env:
        steps.append(f"cp .env.example .env, renseignez {key_env}, puis chargez-le")
    steps += [f"petri-decide doctor {workflow}", f"petri-decide verify {workflow}"]
    steps.append(f"petri-decide run {workflow} {directory / 'requests.jsonl'}")
    print("Étapes suivantes :", file=out)
    for number, step in enumerate(steps, 1):
        print(f"  {number}. {step}", file=out)
    return 0


def _cmd_verify(args: argparse.Namespace, out: TextIO) -> int:
    orchestrator = Orchestrator(args.config, require_verified=False)
    report = orchestrator.verify(smoke=not args.no_smoke)
    if args.json:
        print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2), file=out)
    else:
        print(report.summary(), file=out)
    return 0 if report.ok and report.smoke_ok else 1


def _cmd_try(args: argparse.Namespace, out: TextIO) -> int:
    orchestrator = Orchestrator(args.config, require_verified=False)
    decision = orchestrator.decide(args.text, args.point)
    print(f"point       : {decision.point}", file=out)
    print(f"label       : {decision.label or '(repli)'}", file=out)
    print(f"transition  : {decision.transition}", file=out)
    score = "-" if decision.score is None else f"{decision.score:.3f}"
    print(f"score       : {score}  ({decision.reason})", file=out)
    print(f"drapeaux    : {', '.join(decision.flags) or '-'}", file=out)
    for label, value in sorted(decision.probabilities.items(), key=lambda kv: -kv[1]):
        print(f"  {label:<14} {value:.3f}", file=out)
    return 0


def _read_items(raw: str) -> list[dict[str, Any]]:
    """Un texte, ou les lignes d'un fichier ``.jsonl`` (``id`` explicite → ``run_id``)."""
    path = Path(raw)
    if path.suffix.lower() != ".jsonl":
        return [{"text": raw}]
    if not path.is_file():
        raise PetriDecideError(
            f"fichier introuvable : {path} (une entrée en .jsonl doit être un fichier ; "
            "vérifiez le chemin)"
        )
    items: list[dict[str, Any]] = []
    seen: dict[str, int] = {}
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
            item: dict[str, Any] = {"text": str(row["text"]), "data": row.get("data")}
            if row.get("id") is None:
                item["id"] = number
            else:
                item["id"] = row["id"]
                item["run_id"] = _run_id_of(row["id"], path, number)
        except (json.JSONDecodeError, KeyError, TypeError, AttributeError):
            raise PetriDecideError(
                f"{path}:{number} : ligne invalide (attendu {{text, data?, id?}})"
            ) from None
        run_id = item.get("run_id")
        if run_id is not None:
            if run_id in seen:
                raise PetriDecideError(
                    f"{path}:{number} : id {run_id!r} déjà utilisé ligne {seen[run_id]} "
                    "(chaque id devient un run_id, qui doit être unique)"
                )
            seen[run_id] = number
        items.append(item)
    return items


def _run_id_of(value: Any, path: Path, number: int) -> str:
    if isinstance(value, bool) or not isinstance(value, str | int):
        raise PetriDecideError(f"{path}:{number} : id doit être un texte ou un entier")
    try:
        return check_run_id(str(value))
    except CheckpointError:
        raise PetriDecideError(
            f"{path}:{number} : id {value!r} invalide comme run_id (1 à 128 caractères parmi "
            "lettres, chiffres, '_', '-', '.')"
        ) from None


def _write_results(rows: list[dict[str, Any]], target: str | None, out: TextIO) -> None:
    if target and target.endswith(".csv"):
        with Path(target).open("w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow(["id", "run_id", "final_state", "path", "calls", "errors", "output"])
            for row in rows:
                writer.writerow(
                    [
                        row["id"],
                        row.get("run_id", ""),
                        row.get("final_state") or "",
                        " > ".join(row.get("path", [])),
                        row.get("calls", ""),
                        len(row.get("errors", [])),
                        json.dumps(row.get("output"), ensure_ascii=False),
                    ]
                )
        return
    lines = [json.dumps(row, ensure_ascii=False) for row in rows]
    if target:
        Path(target).write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    else:
        for line in lines:
            print(line, file=out)


def _retention(args: argparse.Namespace) -> float | None:
    if not getattr(args, "retention", None):
        return None
    if not args.checkpoints:
        raise PetriDecideError("--retention demande --checkpoints DOSSIER")
    return _duration(args.retention)


def _check_reviewers(orchestrator: Orchestrator, args: argparse.Namespace) -> None:
    """Pas d'approbation automatique *implicite* en exécution réelle (``run``/``resume``).

    Un relecteur absent de ``humans`` approuverait tout en silence : on refuse, sauf
    ``--allow-approve-all``. Un ``type: approve_all`` écrit dans la configuration est un
    choix explicite et versionné : simple avertissement sur la sortie d'erreur.
    """
    implicit = sorted(orchestrator._implicit_reviewers)
    if implicit and not args.allow_approve_all:
        names = ", ".join(implicit)
        raise PetriDecideError(
            f"relecteur(s) {names} sans politique dans humans : les revues seraient approuvées "
            "automatiquement. Configurez humans."
            f"{implicit[0]} (interactive, reject_if_matches, reject_all...), ou, pour un "
            "essai, relancez avec --allow-approve-all ou déclarez "
            f"humans.{implicit[0]}: {{type: approve_all}}"
        )
    for warning in orchestrator.verify(smoke=False).warnings:
        if warning.startswith("relecteur "):
            print(f"avertissement : {warning}", file=args.err)


def _cmd_run(args: argparse.Namespace, out: TextIO) -> int:
    orchestrator = Orchestrator(
        args.config,
        audit=[JsonlAuditSink(args.audit)] if args.audit else [],
        checkpoints=FileCheckpointStore(args.checkpoints) if args.checkpoints else None,
        retention=_retention(args),
    )
    _check_reviewers(orchestrator, args)
    items = _read_items(args.input)
    results = orchestrator.run_many(
        [
            {
                "text": i["text"],
                "data": i.get("data"),
                **({"run_id": i["run_id"]} if "run_id" in i else {}),
            }
            for i in items
        ],
        concurrency=args.concurrency,
        return_exceptions=True,
    )
    rows: list[dict[str, Any]] = []
    failures = 0
    for item, result in zip(items, results, strict=True):
        if isinstance(result, Result):
            rows.append({"id": item.get("id", 1), **result.to_dict()})
        else:
            failures += 1
            rows.append({"id": item.get("id", 1), "error": f"{type(result).__name__}: {result}"})
    _write_results(rows, args.out, out)
    if args.out:
        print(f"{len(rows) - failures}/{len(rows)} runs terminés → {args.out}", file=out)
    return 0 if failures == 0 else 1


def _cmd_resume(args: argparse.Namespace, out: TextIO) -> int:
    orchestrator = Orchestrator(
        args.config,
        audit=[JsonlAuditSink(args.audit)] if args.audit else [],
        checkpoints=FileCheckpointStore(args.checkpoints),
        retention=_retention(args),
    )
    _check_reviewers(orchestrator, args)
    result = orchestrator.resume(args.run_id, force=args.force)
    print(json.dumps(result.to_dict(), ensure_ascii=False), file=out)
    return 0


def _cmd_calibrate(args: argparse.Namespace, out: TextIO) -> int:
    orchestrator = Orchestrator(args.config, require_verified=False)
    name = args.point or next(iter(orchestrator.gates), None)
    if name is None or name not in orchestrator.gates:
        raise PetriDecideError(f"point de décision inconnu : {name!r}")
    gate = orchestrator.gates[name]
    samples = load_labeled(args.labeled)
    usable = usable_count(gate, samples)
    counts = {"usable": usable, "ignored": len(samples) - usable, "total": len(samples)}
    if args.fit_temperature:
        return _calibrate_temperature(args, out, name, gate, samples)
    if args.conformal:
        return _calibrate_conformal(args, out, name, gate, samples, counts)
    return _calibrate_sweep(args, out, name, gate, samples, counts)


def _cmd_fit_bias(args: argparse.Namespace, out: TextIO) -> int:
    orchestrator = Orchestrator(args.config, require_verified=False)
    name = args.point or next(iter(orchestrator.gates), None)
    if name is None or name not in orchestrator.gates:
        raise PetriDecideError(f"point de décision inconnu : {name!r}")
    texts = load_texts(args.texts)
    bias = fit_label_bias(orchestrator.gates[name], texts)
    bias.save(args.out)
    ignored = len(texts) - bias.samples
    if args.json:
        payload = {**bias.to_dict(), "ignored": ignored, "out": args.out}
        print(json.dumps(payload, ensure_ascii=False, indent=2), file=out)
        return 0
    print(
        f"Point {name!r}: bias fitted on {bias.samples} text(s)"
        + (f" ({ignored} malformed input(s) ignored)" if ignored else ""),
        file=out,
    )
    for label, offset in sorted(bias.offsets.items(), key=lambda item: -item[1]):
        print(f"  {label:24s} {offset:+.3f}", file=out)
    print(
        f"Written to {args.out}. In the configuration, point {name!r}:  bias: {args.out}\n"
        "Then recalibrate (tau sweep or --conformal): the probabilities change.",
        file=out,
    )
    return 0


def _calibrate_temperature(
    args: argparse.Namespace, out: TextIO, name: str, gate: Any, samples: list[Any]
) -> int:
    fit = fit_temperature(gate, samples)
    if args.json:
        payload = {
            "point": name,
            "temperature": fit.temperature,
            "nll": fit.nll,
            "nll_at_1": fit.nll_at_1,
            "samples": fit.samples,
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2), file=out)
        return 0
    print(
        f"Point {name!r}: temperature {fit.temperature:.2f} on {fit.samples} example(s) "
        f"(negative log-likelihood {fit.nll:.4f}, {fit.nll_at_1:.4f} at T = 1); "
        f"in the configuration, point {name!r}:  temperature: {fit.temperature:.2f}\n"
        "Then recalibrate (tau sweep or --conformal) on a separate set.",
        file=out,
    )
    return 0


def _counted(counts: dict[str, int]) -> str:
    ignored = counts["ignored"]
    return f"{counts['usable']} exemples exploitables" + (
        f" ({ignored} entrée(s) malformée(s) ignorée(s) sur {counts['total']})" if ignored else ""
    )


def _calibrate_sweep(
    args: argparse.Namespace,
    out: TextIO,
    name: str,
    gate: Any,
    samples: list[Any],
    counts: dict[str, int],
) -> int:
    rows = sweep_tau(gate, samples)
    target = args.target_accuracy
    best = recommend_tau(rows, target) if target is not None else None
    warnings: list[str] = []
    if args.eval:
        warnings.append("--eval n'est utilisé qu'avec --conformal : ignoré")
    if best is not None:
        routed = round(best.coverage * counts["usable"])
        if routed < MIN_RELIABLE_ROUTED:
            warnings.append(
                f"estimation fondée sur {routed} exemple(s) routé(s) automatiquement : "
                f"peu fiable en dessous de {MIN_RELIABLE_ROUTED}, ajoutez des exemples étiquetés"
            )
    if args.json:
        payload: dict[str, Any] = {
            "point": name,
            **counts,
            "rows": [
                {
                    "tau": r.tau,
                    "auto_rate": r.auto_rate,
                    "accuracy": r.accuracy,
                    "fallback_rate": r.fallback_rate,
                }
                for r in rows
            ],
            "target_accuracy": target,
            "recommended_tau": None if best is None else best.tau,
            "warnings": warnings,
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2), file=out)
        return 0
    print(f"Point {name!r} : {_counted(counts)}", file=out)
    print("  tau   routage auto  exactitude auto  repli", file=out)
    for row in rows:
        mark = "  ← recommandé" if best is not None and row.tau == best.tau else ""
        print(
            f"  {row.tau:.2f}   {row.auto_rate:6.1%}        {row.accuracy:6.1%}"
            f"        {row.fallback_rate:6.1%}{mark}",
            file=out,
        )
    print(
        "  (routage auto = couverture du routage : part décidée sans repli ; à ne pas "
        "confondre avec la couverture conforme de --conformal --eval)",
        file=out,
    )
    if target is not None:
        if best is None:
            print(
                f"Aucun tau n'atteint {target:.0%} d'exactitude sur la part routée : "
                "améliorez les descriptions des labels, ajoutez des exemples, ou visez moins.",
                file=out,
            )
        else:
            print(
                f"tau recommandé : {best.tau:.2f} (routage auto {best.auto_rate:.1%}, "
                f"exactitude {best.accuracy:.1%} ≥ {target:.0%}) ; dans la configuration, "
                f"point {name!r} :  tau: {best.tau:.2f}",
                file=out,
            )
    for warning in warnings:
        print(f"  ⚠ {warning}", file=out)
    return 0


def _calibrate_conformal(
    args: argparse.Namespace,
    out: TextIO,
    name: str,
    gate: Any,
    samples: list[Any],
    counts: dict[str, int],
) -> int:
    calibration = calibrate_conformal(gate, samples, alpha=args.alpha, mode=args.mode)
    calibration.save(args.out)
    warnings = list(calibration.warnings)
    evaluation_payload: dict[str, Any] | None = None
    if args.eval:
        evaluation = load_labeled(args.eval)
        shared = shared_examples(samples, evaluation)
        if shared:
            warnings.append(
                f"{len(shared)} exemple(s) d'évaluation figurent aussi dans le jeu de "
                "calibration : la couverture mesurée sera optimiste ; utilisez des jeux "
                "disjoints"
            )
        report = evaluate_gate(gate, calibration, evaluation)
        evaluation_payload = {
            "n": report.n,
            "coverage": report.coverage,
            "target_coverage": 1 - args.alpha,
            "auto_rate": report.singleton_rate,
            "auto_accuracy": report.singleton_accuracy,
            "mean_set_size": report.mean_set_size,
            "shared_with_calibration": len(shared),
        }
    if args.json:
        payload = {
            "point": name,
            **counts,
            "mode": args.mode,
            "alpha": args.alpha,
            "out": str(args.out),
            "labels": {
                label: {
                    "threshold": calibration.threshold(label),
                    "count": calibration.counts[label],
                }
                for label in calibration.labels
            },
            "warnings": warnings,
            "evaluation": evaluation_payload,
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2), file=out)
        return 0
    print(f"Calibration conforme ({args.mode}, alpha={args.alpha}) écrite : {args.out}", file=out)
    print(f"  {_counted(counts)}", file=out)
    for label in calibration.labels:
        print(
            f"  {label:<14} seuil p ≥ {calibration.threshold(label):.3f}"
            f"  ({calibration.counts[label]} ex.)",
            file=out,
        )
    for warning in warnings:
        print(f"  ⚠ {warning}", file=out)
    print(f"Ajoutez au point {name!r} :  conformal: {args.out}", file=out)
    if evaluation_payload is not None:
        print(
            f"Évaluation ({evaluation_payload['n']} ex.) : couverture conforme "
            f"{evaluation_payload['coverage']:.1%} (label vrai dans l'ensemble prédit ; "
            f"cible ≥ {1 - args.alpha:.0%}), routage auto {evaluation_payload['auto_rate']:.1%},"
            f" exactitude auto {evaluation_payload['auto_accuracy']:.1%}",
            file=out,
        )
    return 0


def _cmd_audit_verify(args: argparse.Namespace, out: TextIO) -> int:
    report = verify_audit(args.file, key_env=args.key_env, allow_incomplete=args.allow_incomplete)
    if args.json:
        print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2), file=out)
    else:
        print(report.summary(), file=out)
    return 0 if report.ok else 1


def _duration(text: str) -> float:
    try:
        return parse_duration(text)
    except ValueError as exc:
        raise PetriDecideError(str(exc)) from None


def _cmd_purge(args: argparse.Namespace, out: TextIO) -> int:
    directory = Path(args.checkpoints)
    if not directory.is_dir():
        raise PetriDecideError(f"dossier de checkpoints introuvable : {directory}")
    store = FileCheckpointStore(directory)
    purged = store.purge(_duration(args.older_than), finished_only=not args.all)
    if args.json:
        payload = {"directory": str(directory), "finished_only": not args.all, "purged": purged}
        print(json.dumps(payload, ensure_ascii=False, indent=2), file=out)
        return 0
    kind = "runs" if args.all else "runs terminés"
    print(f"{len(purged)} checkpoint(s) supprimé(s) ({kind}) dans {directory}", file=out)
    for run_id in purged:
        print(f"  {run_id}", file=out)
    return 0


def _cmd_doctor(args: argparse.Namespace, out: TextIO) -> int:
    report = diagnose(
        args.config, load_models=args.load_models, compare_quantized=args.compare_quantized
    )
    if args.json:
        print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2), file=out)
    else:
        for line in render(report):
            print(line, file=out)
    return 0 if report.ok else 1


_COMMANDS = {
    "init": _cmd_init,
    "doctor": _cmd_doctor,
    "verify": _cmd_verify,
    "try": _cmd_try,
    "run": _cmd_run,
    "resume": _cmd_resume,
    "calibrate": _cmd_calibrate,
    "fit-bias": _cmd_fit_bias,
    "audit-verify": _cmd_audit_verify,
    "purge": _cmd_purge,
}


def _safe_console(stream: TextIO) -> TextIO:
    r"""Sortie standard qui ne plante jamais sur un caractère non représentable.

    Sous Windows, une sortie redirigée (fichier, tube) prend l'encodage de la page de
    code (cp1252...) : ``✓``, ``→`` ou un texte étranger y lèveraient
    ``UnicodeEncodeError``. Ils sont alors écrits en échappement ``\uXXXX`` (valide
    dans du JSON). Une console déjà en UTF-8 n'est pas modifiée.
    """
    encoding = (getattr(stream, "encoding", None) or "").lower().replace("-", "")
    reconfigure = getattr(stream, "reconfigure", None)
    if encoding not in ("utf8", "utf8sig") and reconfigure is not None:
        # flux non reconfigurable : on le laisse tel quel
        with contextlib.suppress(ValueError, OSError):
            reconfigure(errors="backslashreplace")
    return stream


def main(
    argv: Sequence[str] | None = None, *, out: TextIO | None = None, err: TextIO | None = None
) -> int:
    """Point d'entrée ; renvoie le code de sortie."""
    out = out or _safe_console(sys.stdout)
    err = err or _safe_console(sys.stderr)
    args = _parser().parse_args(argv)
    args.err = err
    try:
        return _COMMANDS[args.command](args, out)
    except (PetriDecideError, ValueError, OSError) as exc:
        print(f"erreur : {exc}", file=err)
        return 2


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
