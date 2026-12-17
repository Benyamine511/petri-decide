"""``petri-decide`` command-line interface.

Commands:

* ``init [DIRECTORY | FILE.yaml]``: starter project, or the reference workflow to adapt;
* ``doctor [CONFIG]``: diagnosis of the installation and of a workflow;
* ``verify CONFIG``: formal proof + control examples (exit code 1 on failure);
* ``try CONFIG TEXT``: shows the routing decision, without executing anything;
* ``run CONFIG INPUT``: runs a text or a JSON Lines file;
* ``resume CONFIG RUN_ID --checkpoints DIRECTORY``: resumes an interrupted run;
* ``calibrate CONFIG LABELED``: ``tau`` sweep or conformal calibration;
* ``evaluate CONFIG EVAL``: routing report on a labeled set, routers compared (0.7.0);
* ``fit-bias CONFIG TEXTS``: per-label bias fitted on unlabeled texts (``bias`` key);
* ``audit-verify FILE``: checks the chain of a JSON Lines audit file;
* ``purge DIRECTORY --older-than 30d``: deletes the checkpoints of finished runs.

Exit codes: 0 success, 1 failed check (proof or altered audit), 2 usage or configuration
error.
"""

from __future__ import annotations

import argparse
import contextlib
import copy
import csv
import json
import math
import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, TextIO

from ._version import __version__
from .audit.chain import DEFAULT_AUDIT_KEY_ENV, verify_audit
from .audit.sinks import JsonlAuditSink
from .config.loader import load_config
from .config.profile import DEFAULT_PROFILE, PROFILES
from .config.reading import read_config_file
from .doctor import diagnose, render
from .effects import _cli as effects_cli
from .errors import CheckpointError, PetriDecideError
from .human.policies import ApproveAll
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
from .routing.evaluation import evaluate_routing, load_evaluation
from .routing.evaluation import render as render_evaluation
from .routing.gate import ROUTER_ERROR
from .routing.point import FALLBACK
from .scaffold import PROVIDERS, TEMPLATE_ALIASES, TEMPLATES, render_workflow, write_project

__all__ = [
    "main",
]


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="petri-decide", description="Verifiable agent orchestration with Petri nets."
    )
    parser.add_argument("--version", action="version", version=f"petri-decide {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    init = sub.add_parser(
        "init",
        help="create a starter project (DIRECTORY) or write the reference workflow (FILE.yaml)",
    )
    init.add_argument(
        "path",
        nargs="?",
        help="project directory, or .yaml/.yml file (default: workflow.yaml)",
    )
    init.add_argument(
        "--template",
        choices=TEMPLATES + tuple(TEMPLATE_ALIASES),
        help="no-llm (default), openai (OpenAI-compatible LLM), strands-decider (local Strands "
        "Decider 2B routing) or gliner (GLiNER2 routing, legacy); "
        "sans-llm is the former name of no-llm",
    )
    init.add_argument(
        "--provider",
        choices=sorted(PROVIDERS),
        help="LLM server: scaleway (default of --template openai), openai, mistral, ollama",
    )
    init.add_argument("--force", action="store_true", help="overwrite existing files")

    verify = sub.add_parser("verify", help="formal proof and control examples")
    verify.add_argument("config")
    verify.add_argument("--no-smoke", action="store_true", help="skip the control examples")
    verify.add_argument("--json", action="store_true", help="report as JSON")

    trial = sub.add_parser("try", help="routing decision without execution")
    trial.add_argument("config")
    trial.add_argument("text")
    trial.add_argument("--point", help="decision point (the first one by default)")

    run = sub.add_parser("run", help="run a text or a JSON Lines file")
    run.add_argument("config")
    run.add_argument("input", help="text, or .jsonl file of {text, data?, id?} lines")
    run.add_argument("--out", help="results file, .jsonl or .csv (otherwise: standard output)")
    run.add_argument("--concurrency", type=int, default=4)
    run.add_argument("--audit", help="JSON Lines audit file")
    run.add_argument("--checkpoints", help="checkpoint directory (resumption after a crash)")
    run.add_argument(
        "--retention",
        help="delete the checkpoints of finished runs older than 30d, 12h... (with --checkpoints)",
    )
    run.add_argument(
        "--allow-approve-all",
        action="store_true",
        help="accept automatic approval of the reviews of an unconfigured reviewer (trials only)",
    )
    run.add_argument(
        "--require-audit-key",
        action="store_true",
        help=f"refuse to start without audit key ({DEFAULT_AUDIT_KEY_ENV})",
    )
    run.add_argument(
        "--keep-finished-data",
        action="store_true",
        help="keep the raw request in the checkpoints of finished runs (erased by default)",
    )

    resume = sub.add_parser("resume", help="resume an interrupted run")
    resume.add_argument("config")
    resume.add_argument("run_id")
    resume.add_argument("--checkpoints", required=True)
    resume.add_argument("--audit")
    resume.add_argument(
        "--force-config", action="store_true", help="accept a modified configuration"
    )
    resume.add_argument(
        "--accept-unsigned",
        action="store_true",
        help="accept an unsigned 0.5.0 checkpoint (without audit key only)",
    )
    resume.add_argument("--force", action="store_true", help="deprecated alias of --force-config")
    resume.add_argument("--retention", help="as for run: 30d, 12h...")
    resume.add_argument("--allow-approve-all", action="store_true", help="as for run")
    resume.add_argument("--require-audit-key", action="store_true", help="as for run")
    resume.add_argument("--keep-finished-data", action="store_true", help="as for run")

    calibrate = sub.add_parser("calibrate", help="tau sweep or conformal calibration")
    calibrate.add_argument("config")
    calibrate.add_argument("labeled", help=".jsonl file of {text, label} lines")
    calibrate.add_argument("--point", help="decision point (the first one by default)")
    calibrate.add_argument("--conformal", action="store_true", help="conformal calibration")
    calibrate.add_argument(
        "--alpha", type=float, default=0.1, help="target risk (coverage 1 - alpha)"
    )
    calibrate.add_argument("--mode", choices=["mondrian", "global"], default="mondrian")
    calibrate.add_argument("--out", default="conformal.json", help="calibration file written")
    calibrate.add_argument("--eval", help="separate set to measure the actual coverage")
    calibrate.add_argument(
        "--target-accuracy",
        type=_fraction,
        help="target accuracy on the routed share (0.9 or 90): recommends a tau whose 95%% "
        "Wilson lower bound reaches it",
    )
    calibrate.add_argument(
        "--max-out-of-scope",
        type=_rate,
        help="with --target-accuracy: also caps the share of out-of-scope examples (label "
        "fallback) routed automatically (0.05 or 5); 95%% Wilson upper bound",
    )
    calibrate.add_argument(
        "--observed-accuracy",
        action="store_true",
        help="recommend on the observed accuracy instead of its lower bound (0.5.0 rule)",
    )
    calibrate.add_argument(
        "--fit-temperature",
        action="store_true",
        help="temperature minimizing the negative log-likelihood (value for the temperature key)",
    )
    calibrate.add_argument("--json", action="store_true", help="result as JSON")

    evaluate = sub.add_parser(
        "evaluate", help="routing report: coverage, fallbacks, errors, confusion (0.7.0)"
    )
    evaluate.add_argument("config")
    evaluate.add_argument("eval", help=".jsonl file of {text, label, tags} lines")
    evaluate.add_argument("--point", help="decision point (the first one by default)")
    evaluate.add_argument(
        "--router",
        action="append",
        help="router of the point for this evaluation (type, or JSON mapping); repeat it "
        "to compare routers on the same set",
    )
    evaluate.add_argument("--json", action="store_true", help="result as JSON")

    fit_bias = sub.add_parser(
        "fit-bias", help="per-label bias correction fitted on unlabeled texts"
    )
    fit_bias.add_argument("config")
    fit_bias.add_argument("texts", help=".jsonl file of {text} lines (labels are ignored)")
    fit_bias.add_argument("--point", help="decision point (the first one by default)")
    fit_bias.add_argument("--out", default="label_bias.json", help="bias file written")
    fit_bias.add_argument("--json", action="store_true", help="result as JSON")

    audit_verify = sub.add_parser(
        "audit-verify", help="check the integrity of an audit file (chaining, signatures)"
    )
    audit_verify.add_argument("file", help="JSON Lines audit file")
    audit_verify.add_argument(
        "--key-env",
        default=DEFAULT_AUDIT_KEY_ENV,
        help=f"variable holding the audit key (default: {DEFAULT_AUDIT_KEY_ENV})",
    )
    audit_verify.add_argument(
        "--previous-key-env",
        action="append",
        default=[],
        metavar="VAR",
        help="variable holding a previous audit key (key rotation; repeatable)",
    )
    audit_verify.add_argument(
        "--allow-incomplete", action="store_true", help="accept unfinished runs"
    )
    audit_verify.add_argument(
        "--head",
        metavar="FILE",
        help="head of the audit (default: FILE.head next to the file, if present); "
        "detects the last runs deleted",
    )
    audit_verify.add_argument("--json", action="store_true", help="report as JSON")

    purge = sub.add_parser("purge", help="delete old checkpoints of finished runs")
    purge.add_argument("checkpoints", help="checkpoint directory")
    purge.add_argument(
        "--older-than",
        required=True,
        help="minimal age: 30d, 12h, 45m, 3600s or a number of seconds; 0: all",
    )
    purge.add_argument(
        "--all",
        action="store_true",
        help="include unfinished runs (they can no longer be resumed)",
    )
    purge.add_argument("--json", action="store_true", help="result as JSON")

    migrate = sub.add_parser(
        "migrate-checkpoints",
        help="rewrite the checkpoints of 0.8.1 or earlier in the current format",
    )
    migrate.add_argument("config")
    migrate.add_argument("--checkpoints", required=True, help="checkpoint directory")
    migrate.add_argument(
        "--accept-unsigned",
        action="store_true",
        help="as for resume: unsigned 0.5.0 checkpoints (without audit key only)",
    )
    migrate.add_argument("--require-audit-key", action="store_true", help="as for run")
    migrate.add_argument("--audit", help="JSON Lines audit of the runs, checked before migrating")
    migrate.add_argument(
        "--allow-unchecked",
        action="store_true",
        help="migrate without --audit (only if the store was never restored from a copy)",
    )
    migrate.add_argument("--json", action="store_true", help="result as JSON")

    effects_cli.add_parser(sub)

    doctor = sub.add_parser(
        "doctor", help="diagnosis: Python, extras, keys (no value), workflow, models"
    )
    doctor.add_argument("config", nargs="?", help="workflow to check (optional)")
    doctor.add_argument("--json", action="store_true", help="report as JSON")
    doctor.add_argument(
        "--load-models", action="store_true", help="actually load the GLiNER models"
    )
    doctor.add_argument(
        "--compare-quantized",
        action="store_true",
        help="gliner-onnx: compare the fp32 and INT8 models on the point examples",
    )
    doctor.add_argument(
        "--profile",
        choices=PROFILES,
        help="check the workflow against this profile (default: the one it declares)",
    )
    return parser


def _rate(text: str) -> float:
    """``0.05``, ``5`` or ``5%`` → 0.05, in [0, 1[ (argparse)."""
    try:
        value = float(text.strip().rstrip("%"))
    except ValueError:
        raise argparse.ArgumentTypeError(f"number expected: {text!r}") from None
    if value >= 1:
        value /= 100
    if not 0 <= value < 1:
        raise argparse.ArgumentTypeError(f"rate outside [0, 1[: {text!r}")
    return value


def _fraction(text: str) -> float:
    """``0.9``, ``90`` or ``90%`` → 0.9 (argparse)."""
    try:
        value = float(text.strip().rstrip("%"))
    except ValueError:
        raise argparse.ArgumentTypeError(f"number expected: {text!r}") from None
    if value > 1:
        value /= 100
    if not 0 < value <= 1:
        raise argparse.ArgumentTypeError(f"accuracy outside ]0, 1]: {text!r}")
    return value


def _cmd_init(args: argparse.Namespace, out: TextIO) -> int:
    template = TEMPLATE_ALIASES.get(args.template, args.template) or "no-llm"
    single_file = (args.path is None and args.template is None and args.provider is None) or (
        args.path is not None and args.path.endswith((".yaml", ".yml"))
    )
    if single_file:
        target = Path(args.path or "workflow.yaml")
        if target.exists() and not args.force:
            raise PetriDecideError(f"{target} already exists (--force to overwrite)")
        target.write_text(render_workflow(template, args.provider), encoding="utf-8", newline="\n")
        print(f"Written: {target}\nNext step: petri-decide verify {target}", file=out)
        return 0
    directory = Path(args.path or ".")
    written = write_project(directory, template, args.provider, force=args.force)
    provider = args.provider or ("scaleway" if template == "openai" else None)
    variant = template + (f", {provider}" if provider else "")
    print(f"Project {variant} created in {directory}:", file=out)
    for path in written:
        print(f"  {path.name}", file=out)
    # Forward slashes on every system: the documented commands, accepted by Windows too.
    workflow = (directory / "workflow.yaml").as_posix()
    requests = (directory / "requests.jsonl").as_posix()
    steps = []
    key_env = PROVIDERS[provider].api_key_env if provider else None
    if key_env:
        steps.append(f"cp .env.example .env, fill in {key_env}, then load it")
    steps += [f"petri-decide doctor {workflow}", f"petri-decide verify {workflow}"]
    # The starter project approves reviews automatically (trial): the flag acknowledges it.
    steps.append(f"petri-decide run {workflow} {requests} --allow-approve-all")
    print("Next steps:", file=out)
    for number, step in enumerate(steps, 1):
        print(f"  {number}. {step}", file=out)
    return 0


def _cmd_verify(args: argparse.Namespace, out: TextIO) -> int:
    orchestrator = Orchestrator(args.config, require_verified=False, profile=DEFAULT_PROFILE)
    report = orchestrator.verify(smoke=not args.no_smoke)
    if args.json:
        print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2), file=out)
    else:
        print(report.summary(), file=out)
    return 0 if report.ok and report.smoke_ok else 1


def _cmd_try(args: argparse.Namespace, out: TextIO) -> int:
    orchestrator = Orchestrator(args.config, require_verified=False, profile=DEFAULT_PROFILE)
    decision = orchestrator.decide(args.text, args.point)
    print(f"point       : {decision.point}", file=out)
    print(f"label       : {decision.label or '(fallback)'}", file=out)
    print(f"transition  : {decision.transition}", file=out)
    score = "-" if decision.score is None else f"{decision.score:.3f}"
    print(f"score       : {score}  ({decision.reason})", file=out)
    print(f"flags       : {', '.join(decision.flags) or '-'}", file=out)
    for label, value in sorted(decision.probabilities.items(), key=lambda kv: -kv[1]):
        print(f"  {label:<14} {value:.3f}", file=out)
    return 0


def _read_items(raw: str) -> list[dict[str, Any]]:
    """A text, or the lines of a ``.jsonl`` file (explicit ``id`` → ``run_id``)."""
    path = Path(raw)
    if path.suffix.lower() != ".jsonl":
        return [{"text": raw}]
    if not path.is_file():
        raise PetriDecideError(
            f"file not found: {path} (a .jsonl input must be a file; check the path)"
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
                f"{path}:{number}: invalid line (expected {{text, data?, id?}})"
            ) from None
        run_id = item.get("run_id")
        if run_id is not None:
            if run_id in seen:
                raise PetriDecideError(
                    f"{path}:{number}: id {run_id!r} already used on line {seen[run_id]} "
                    "(each id becomes a run_id, which must be unique)"
                )
            seen[run_id] = number
        items.append(item)
    return items


def _run_id_of(value: Any, path: Path, number: int) -> str:
    if isinstance(value, bool) or not isinstance(value, str | int):
        raise PetriDecideError(f"{path}:{number}: id must be a text or an integer")
    try:
        return check_run_id(str(value))
    except CheckpointError:
        raise PetriDecideError(
            f"{path}:{number}: id {value!r} invalid as a run_id (1 to 128 characters among "
            "letters, digits, '_', '-', '.')"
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
        raise PetriDecideError("--retention requires --checkpoints DIRECTORY")
    return _duration(args.retention)


def _check_reviewers(orchestrator: Orchestrator, args: argparse.Namespace) -> None:
    """No automatic approval in a real execution (``run``/``resume``) without the flag.

    A reviewer absent from ``humans`` (implicit) or configured as ``approve_all`` (even
    ``trial_only``) would approve every review: refused (exit code 2) unless
    ``--allow-approve-all``, the per-execution acknowledgement of a trial (0.8.0; in 0.7.1
    a configured ``approve_all`` only warned and the flag had no effect on it).
    """
    implicit = sorted(orchestrator.implicit_reviewers)
    configured = sorted(
        name
        for name, policy in orchestrator.humans.items()
        if isinstance(policy, ApproveAll) and name not in orchestrator.implicit_reviewers
    )
    if implicit and not args.allow_approve_all:
        names = ", ".join(implicit)
        raise PetriDecideError(
            f"reviewer(s) {names} without a policy in humans: the reviews would be approved "
            "automatically. Configure humans."
            f"{implicit[0]} (interactive, reject_if_matches, reject_all...), or, for a "
            "trial, run again with --allow-approve-all"
        )
    if configured and not args.allow_approve_all:
        names = ", ".join(configured)
        raise PetriDecideError(
            f"reviewer(s) {names} configured as approve_all: every review would be approved "
            "automatically, this is not a human review. For a trial, run again with "
            "--allow-approve-all (trial_only: true only silences the warning of the "
            f"Python API); in production, configure humans.{configured[0]} "
            "(interactive, reject_if_matches, reject_all...)"
        )
    for warning in orchestrator.verify(smoke=False).warnings:
        if warning.startswith(("reviewer ", "audit without audit key")):
            print(f"warning: {warning}", file=args.err)


def _warn_router_errors(results: Sequence[Any], err: TextIO) -> None:
    """Warn on stderr when requests ended on ``router_error`` (0.8.1).

    A router that fails (a local model that cannot be loaded...) sends every request to the
    fallback, usually a human review: the runs finish, the exit code stays 0, and without
    this line nothing says that the router decided nothing. The first error is quoted
    (one line, as traced in the run; never the request text).
    """
    hit = [
        result
        for result in results
        if isinstance(result, Result) and any(d.reason == ROUTER_ERROR for d in result.decisions)
    ]
    if not hit:
        return
    first = next((e for e in hit[0].errors if ": router: " in e), "")
    detail = f"; first error: {first.splitlines()[0][:200]}" if first else ""
    print(
        f"warning: {len(hit)}/{len(results)} request(s) ended on router_error: the router "
        "failed and the fallback (usually a human review) decided instead of it"
        f"{detail}. Diagnose with: petri-decide doctor --load-models",
        file=err,
    )


def _cmd_run(args: argparse.Namespace, out: TextIO) -> int:
    if args.concurrency < 1:  # 0.7.1 accepted 0 and negative values (audit B5)
        raise PetriDecideError(f"--concurrency: at least 1 expected, got {args.concurrency}")
    orchestrator = Orchestrator(
        args.config,
        audit=[JsonlAuditSink(args.audit)] if args.audit else [],
        checkpoints=FileCheckpointStore(args.checkpoints) if args.checkpoints else None,
        retention=_retention(args),
        require_audit_key=args.require_audit_key,
        keep_finished_data=args.keep_finished_data,
    )
    _check_reviewers(orchestrator, args)
    items = _read_items(args.input)
    # 0.6.0: close() waits for the background purge and closes the audit file.
    with orchestrator:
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
        print(f"{len(rows) - failures}/{len(rows)} runs finished → {args.out}", file=out)
    _warn_router_errors(results, args.err)
    return 0 if failures == 0 else 1


def _cmd_resume(args: argparse.Namespace, out: TextIO) -> int:
    orchestrator = Orchestrator(
        args.config,
        audit=[JsonlAuditSink(args.audit)] if args.audit else [],
        checkpoints=FileCheckpointStore(args.checkpoints),
        retention=_retention(args),
        require_audit_key=args.require_audit_key,
        keep_finished_data=args.keep_finished_data,
    )
    _check_reviewers(orchestrator, args)
    with orchestrator:
        result = orchestrator.resume(
            args.run_id,
            force_config=args.force_config or args.force,
            accept_unsigned=args.accept_unsigned,
        )
    print(json.dumps(result.to_dict(), ensure_ascii=False), file=out)
    return 0


def _cmd_calibrate(args: argparse.Namespace, out: TextIO) -> int:
    orchestrator = Orchestrator(args.config, require_verified=False, profile=DEFAULT_PROFILE)
    name = args.point or next(iter(orchestrator.gates), None)
    if name is None or name not in orchestrator.gates:
        raise PetriDecideError(f"unknown decision point: {name!r}")
    gate = orchestrator.gates[name]
    samples = load_labeled(args.labeled)
    usable = usable_count(gate, samples)
    counts = {"usable": usable, "ignored": len(samples) - usable, "total": len(samples)}
    if FALLBACK not in gate.point.label_names:  # out-of-scope examples (0.6.1)
        counts["out_of_scope"] = sum(sample.label == FALLBACK for sample in samples)
    if args.fit_temperature:
        return _calibrate_temperature(args, out, name, gate, samples)
    if args.conformal:
        return _calibrate_conformal(args, out, name, gate, samples, counts)
    return _calibrate_sweep(args, out, name, gate, samples, counts)


def _evaluate_with(
    raw: dict[str, Any], base: Path, point: str | None, router: Any, cases: Any
) -> dict[str, Any]:
    """Report of one router.

    With ``router`` given, a router that cannot be built or loaded (optional extra,
    model) is reported unavailable instead of stopping the comparison.
    """
    if router is not None:
        routing = raw.get("routing") or []
        # A single mapping is the form written by ``init`` (and accepted by the loader):
        # it crashed with a TypeError in 0.7.1 (audit B3).
        specs = [routing] if isinstance(routing, Mapping) else list(routing)
        for spec in specs:
            if isinstance(spec, dict) and (point is None or spec.get("name") == point):
                spec["router"] = router
                break
        else:
            raise PetriDecideError(f"unknown decision point: {point!r}")
    try:
        orchestrator = Orchestrator(
            load_config(raw, base_dir=base), require_verified=False, profile=DEFAULT_PROFILE
        )
        name = point or next(iter(orchestrator.gates), None)
        if name is None or name not in orchestrator.gates:
            raise PetriDecideError(f"unknown decision point: {name!r}")
        gate = orchestrator.gates[name]
        gate.raw_probabilities(cases[0].text if cases else "probe")
    except Exception as exc:
        if router is None:
            raise
        return {"unavailable": f"{type(exc).__name__}: {exc}"}
    return {"report": evaluate_routing(gate, cases)}


def _cmd_evaluate(args: argparse.Namespace, out: TextIO) -> int:
    cases = load_evaluation(args.eval)
    routers = args.router or [None]
    rows = []
    for spec in routers:
        router = (
            None
            if spec is None
            else (json.loads(spec) if spec.lstrip().startswith("{") else {"type": spec})
        )
        raw = copy.deepcopy(dict(read_config_file(args.config)))
        result = _evaluate_with(raw, Path(args.config).resolve().parent, args.point, router, cases)
        rows.append({"router": spec or "configured", **result})
    if args.json:
        payload = [
            {**row, "report": row["report"].to_dict()} if "report" in row else row for row in rows
        ]
        print(json.dumps({"routers": payload}, ensure_ascii=False, indent=2), file=out)
        return 0
    for row in rows:
        print(f"Router: {row['router']}", file=out)
        print(
            render_evaluation(row["report"])
            if "report" in row
            else f"  unavailable: {row['unavailable']}",
            file=out,
        )
    return 0


def _cmd_fit_bias(args: argparse.Namespace, out: TextIO) -> int:
    orchestrator = Orchestrator(args.config, require_verified=False, profile=DEFAULT_PROFILE)
    name = args.point or next(iter(orchestrator.gates), None)
    if name is None or name not in orchestrator.gates:
        raise PetriDecideError(f"unknown decision point: {name!r}")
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
    outside = counts.get("out_of_scope", 0)
    return (
        f"{counts['usable']} usable examples"
        + (f", including {outside} out-of-scope example(s) (label fallback)" if outside else "")
        + (f" ({ignored} malformed input(s) ignored out of {counts['total']})" if ignored else "")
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
    cap = args.max_out_of_scope
    best = (
        recommend_tau(
            rows, target, conservative=not args.observed_accuracy, max_out_of_scope_rate=cap
        )
        if target is not None
        else None
    )
    outside = counts.get("out_of_scope", 0)
    warnings: list[str] = []
    if args.eval:
        warnings.append("--eval is only used with --conformal: ignored")
    if cap is not None and target is None:
        warnings.append("--max-out-of-scope is only used with --target-accuracy: ignored")
    if cap is not None and not outside:
        warnings.append(
            "--max-out-of-scope without out-of-scope example (label fallback): "
            "no tau can be shown to meet it"
        )
    if best is not None:
        routed = best.routed
        if routed < MIN_RELIABLE_ROUTED:
            warnings.append(
                f"estimate based on {routed} automatically routed example(s): "
                f"unreliable below {MIN_RELIABLE_ROUTED}, add labeled examples"
            )
    if args.json:
        payload: dict[str, Any] = {
            "point": name,
            **counts,
            "rows": [
                {
                    "tau": r.tau,
                    "auto_rate": r.auto_rate,
                    "accuracy": _finite(r.accuracy),
                    "accuracy_lower": r.accuracy_lower,
                    "routed": r.routed,
                    "fallback_rate": r.fallback_rate,
                    "out_of_scope_routed": r.out_of_scope_routed,
                    "out_of_scope_rate": _finite(r.out_of_scope_rate),
                }
                for r in rows
            ],
            "target_accuracy": target,
            "max_out_of_scope": cap,
            "recommended_tau": None if best is None else best.tau,
            "warnings": warnings,
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2), file=out)
        return 0
    print(f"Point {name!r}: {_counted(counts)}", file=out)
    header = "  tau   auto routing  auto accuracy  (95% low)    fallback"
    print(header + ("   out of scope routed" if outside else ""), file=out)
    for row in rows:
        mark = "  ← recommended" if best is not None and row.tau == best.tau else ""
        leak = f"      {_percent(row.out_of_scope_rate)}" if outside else ""
        print(
            f"  {row.tau:.2f}   {row.auto_rate:6.1%}        {_percent(row.accuracy)}"
            f"     {row.accuracy_lower:6.1%}       {row.fallback_rate:6.1%}{leak}{mark}",
            file=out,
        )
    print(
        "  (auto routing = routing coverage: share decided without fallback; not to be "
        "confused with the conformal coverage of --conformal --eval)",
        file=out,
    )
    if target is not None:
        if best is None:
            capped = f" with at most {cap:.0%} of out-of-scope routed" if cap is not None else ""
            print(
                f"No tau reaches {target:.0%} accuracy on the routed share{capped}: "
                "improve the label descriptions, add examples, or aim lower.",
                file=out,
            )
        else:
            print(
                f"recommended tau: {best.tau:.2f} (auto routing {best.auto_rate:.1%}, "
                f"accuracy {best.accuracy:.1%}, 95% lower bound {best.accuracy_lower:.1%} "
                f"≥ {target:.0%}"
                + (
                    f", out of scope routed {_percent(best.out_of_scope_rate).strip()}"
                    if outside
                    else ""
                )
                + f"); in the configuration, point {name!r}:  tau: {best.tau:.2f}",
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
                f"{len(shared)} evaluation example(s) also appear in the calibration "
                "set: the measured coverage will be optimistic; use disjoint sets"
            )
        report = evaluate_gate(gate, calibration, evaluation)
        evaluation_payload = {
            "n": report.n,
            "coverage": report.coverage,
            "target_coverage": 1 - args.alpha,
            "auto_rate": report.singleton_rate,
            "auto_accuracy": _finite(report.singleton_accuracy),
            "mean_set_size": report.mean_set_size,
            "shared_with_calibration": len(shared),
            "out_of_scope": report.out_of_scope,
            "out_of_scope_rate": _finite(report.out_of_scope_rate),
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
    print(f"Conformal calibration ({args.mode}, alpha={args.alpha}) written: {args.out}", file=out)
    print(f"  {_counted(counts)}", file=out)
    for label in calibration.labels:
        print(
            f"  {label:<14} threshold p ≥ {calibration.threshold(label):.3f}"
            f"  ({calibration.counts[label]} ex.)",
            file=out,
        )
    for warning in warnings:
        print(f"  ⚠ {warning}", file=out)
    print(f"Add to point {name!r}:  conformal: {args.out}", file=out)
    if evaluation_payload is not None:
        print(
            f"Evaluation ({evaluation_payload['n']} ex.): conformal coverage "
            f"{evaluation_payload['coverage']:.1%} (true label in the predicted set; "
            f"target ≥ {1 - args.alpha:.0%}), auto routing {evaluation_payload['auto_rate']:.1%},"
            f" auto accuracy {_percent(report.singleton_accuracy).strip()}"
            + (
                f", out of scope routed {_percent(report.out_of_scope_rate).strip()} "
                f"of {report.out_of_scope}"
                if report.out_of_scope
                else ""
            ),
            file=out,
        )
    return 0


def _finite(value: float) -> float | None:
    """``None`` instead of ``nan`` in JSON output (nothing measured, 0.6.0)."""
    return None if math.isnan(value) else value


def _percent(value: float) -> str:
    return "     —" if math.isnan(value) else f"{value:6.1%}"


def _cmd_audit_verify(args: argparse.Namespace, out: TextIO) -> int:
    previous = [os.environ[name] for name in args.previous_key_env if os.environ.get(name)]
    missing = [name for name in args.previous_key_env if not os.environ.get(name)]
    if missing:
        raise PetriDecideError(f"--previous-key-env: variable(s) not set: {', '.join(missing)}")
    report = verify_audit(
        args.file,
        keys=previous,
        key_env=args.key_env,
        allow_incomplete=args.allow_incomplete,
        head=args.head,
    )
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
        raise PetriDecideError(f"checkpoint directory not found: {directory}")
    store = FileCheckpointStore(directory)
    purged = store.purge(_duration(args.older_than), finished_only=not args.all)
    if args.json:
        payload = {"directory": str(directory), "finished_only": not args.all, "purged": purged}
        print(json.dumps(payload, ensure_ascii=False, indent=2), file=out)
        return 0
    kind = "runs" if args.all else "finished runs"
    print(f"{len(purged)} checkpoint(s) deleted ({kind}) in {directory}", file=out)
    for run_id in purged:
        print(f"  {run_id}", file=out)
    return 0


def _cmd_migrate_checkpoints(args: argparse.Namespace, out: TextIO) -> int:
    directory = Path(args.checkpoints)
    if not directory.is_dir():
        raise PetriDecideError(f"checkpoint directory not found: {directory}")
    with Orchestrator(
        args.config,
        checkpoints=FileCheckpointStore(directory),
        audit=[JsonlAuditSink(args.audit)] if args.audit else [],
        require_audit_key=args.require_audit_key,
        profile=DEFAULT_PROFILE,  # rewrites checkpoints, runs nothing
    ) as orchestrator:
        migrated = orchestrator.migrate_checkpoints(
            accept_unsigned=args.accept_unsigned, allow_unchecked=args.allow_unchecked
        )
    if args.json:
        payload = {"directory": str(directory), "migrated": migrated}
        print(json.dumps(payload, ensure_ascii=False, indent=2), file=out)
        return 0
    print(f"{len(migrated)} checkpoint(s) migrated to the current format in {directory}", file=out)
    for run_id in migrated:
        print(f"  {run_id}", file=out)
    return 0


def _cmd_doctor(args: argparse.Namespace, out: TextIO) -> int:
    report = diagnose(
        args.config,
        load_models=args.load_models,
        compare_quantized=args.compare_quantized,
        profile=args.profile,
    )
    if args.json:
        print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2), file=out)
    else:
        for line in render(report):
            print(line, file=out)
    return 0 if report.ok else 1


_COMMANDS = {
    "effects": effects_cli.run,
    "init": _cmd_init,
    "doctor": _cmd_doctor,
    "verify": _cmd_verify,
    "try": _cmd_try,
    "run": _cmd_run,
    "resume": _cmd_resume,
    "calibrate": _cmd_calibrate,
    "evaluate": _cmd_evaluate,
    "fit-bias": _cmd_fit_bias,
    "audit-verify": _cmd_audit_verify,
    "purge": _cmd_purge,
    "migrate-checkpoints": _cmd_migrate_checkpoints,
}


def _safe_console(stream: TextIO) -> TextIO:
    r"""Standard output that never crashes on a character it cannot represent.

    On Windows, a redirected output (file, pipe) takes the code page encoding
    (cp1252...): ``✓``, ``→`` or a foreign text would raise ``UnicodeEncodeError`` there.
    They are then written as ``\uXXXX`` escapes (valid in JSON). A console already in
    UTF-8 is not modified.
    """
    encoding = (getattr(stream, "encoding", None) or "").lower().replace("-", "")
    reconfigure = getattr(stream, "reconfigure", None)
    if encoding not in ("utf8", "utf8sig") and reconfigure is not None:
        # stream that cannot be reconfigured: left as is
        with contextlib.suppress(ValueError, OSError):
            reconfigure(errors="backslashreplace")
    return stream


def main(
    argv: Sequence[str] | None = None, *, out: TextIO | None = None, err: TextIO | None = None
) -> int:
    """Entry point; returns the exit code."""
    out = out or _safe_console(sys.stdout)
    err = err or _safe_console(sys.stderr)
    args = _parser().parse_args(argv)
    args.err = err
    try:
        return _COMMANDS[args.command](args, out)
    except (PetriDecideError, ValueError, OSError) as exc:
        print(f"error: {exc}", file=err)
        return 2


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
