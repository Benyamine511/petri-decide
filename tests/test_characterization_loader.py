"""Characterization tests for the configuration loader and ``verify_net``.

They pin the current behavior (accepted configurations, exact error message and
precedence of checks, full proof report) before the complex functions are refactored.
The expected values live in ``tests/data/characterization.json``; regenerate them only
for an intended change, then review the diff::

    python tests/test_characterization_loader.py
"""

from __future__ import annotations

import dataclasses
import enum
import json
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from helpers import CLAIMS, EXAMPLES, TEMPLATE, base_config, cycle_config, fan_config, load_yaml
from petri_decide import ConfigError, load_config, verify_net

SNAPSHOT = Path(__file__).resolve().parent / "data" / "characterization.json"

Mutation = Callable[[dict[str, Any]], Any]


def _plain(value: Any) -> Any:
    """JSON-friendly, deterministic view of a loaded object."""
    if isinstance(value, enum.Enum):
        return value.value
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {f.name: _plain(getattr(value, f.name)) for f in dataclasses.fields(value)}
    if isinstance(value, Mapping):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, list | tuple | set | frozenset):
        items = [_plain(v) for v in value]
        return sorted(items, key=repr) if isinstance(value, set | frozenset) else items
    if isinstance(value, Path):
        return "<path>"
    return value


def _summary(cfg: Any) -> dict[str, Any]:
    net = cfg.net
    return {
        "places": list(net.places),
        "initial": _plain(net.initial),
        "terminal": _plain(net.terminal),
        "budgets": _plain(net.budgets),
        "max_fires": net.max_fires,
        "max_calls": net.max_calls,
        "parallel": net.parallel,
        "transitions": _plain(net.transitions),
        "sites": _plain(net.sites),
        "points": [{k: v for k, v in _plain(p).items() if k != "conformal"} for p in cfg.points],
        "executors": _plain(cfg.executors),
        "humans": _plain(cfg.humans),
        "detectors": _plain(cfg.detectors),
        "fingerprint": cfg.fingerprint,
    }


def _proof(net: Any, **kwargs: Any) -> dict[str, Any]:
    return _plain(verify_net(net, **kwargs))


def _outcome(config: Any) -> dict[str, Any]:
    try:
        cfg = load_config(config)
    except ConfigError as exc:
        return {"error": str(exc)}
    return {"summary": _summary(cfg), "proof": _proof(cfg.net)}


# -- mutations of base_config() -------------------------------------------------------


def _set(path: str, value: Any) -> Mutation:
    def apply(cfg: dict[str, Any]) -> None:
        *parents, last = path.split("/")
        node: Any = cfg
        for part in parents:
            node = node[int(part)] if isinstance(node, list) else node[part]
        node[last] = value

    return apply


def _delete(path: str) -> Mutation:
    def apply(cfg: dict[str, Any]) -> None:
        *parents, last = path.split("/")
        node: Any = cfg
        for part in parents:
            node = node[part]
        del node[last]

    return apply


def _all(*mutations: Mutation) -> Mutation:
    def apply(cfg: dict[str, Any]) -> None:
        for mutation in mutations:
            mutation(cfg)

    return apply


def _second_point_own_place(cfg: dict[str, Any]) -> None:
    cfg["net"]["places"].append("inbox")
    cfg["net"]["initial"]["inbox"] = 1
    cfg["net"]["transitions"]["go2"] = {"pre": {"inbox": 1}, "post": {"done": 1}}
    cfg["net"]["transitions"]["hold2"] = {"pre": {"inbox": 1}, "post": {"rejected": 1}}
    second = {
        "name": "tri2",
        "source": "inbox",
        "fallback": "hold2",
        "labels": {"a": {"transition": "go2"}},
    }
    cfg["routing"] = [cfg["routing"], second]


T = "net/transitions"
R = "routing"

MUTATIONS: dict[str, Mutation] = {
    "valid": lambda cfg: None,
    "valid_two_points": _second_point_own_place,
    "valid_full_options": _all(
        _set(f"{T}/execute/outcomes", {"partial": "execute_partial"}),
        _set(f"{T}/execute_partial", {"pre": {"work": 1}, "post": {"review": 1}}),
        _set(f"{T}/execute/max_calls", 2),
        _set(f"{T}/execute/store", "result"),
        _set(f"{T}/go/priority", 3),
        _set(f"{T}/go/hook", "module:function"),
        _set(f"{T}/approve/reviewer", "lead"),
        _set(f"{T}/reject/reviewer", "lead"),
        _set(f"{R}/field", "body"),
        _set(f"{R}/instruction", "Classify."),
        _set(f"{R}/max_chars", 500),
        _set(f"{R}/whitespace_is_corruption", True),
        _set(f"{R}/labels/auto/description", "automatic"),
        _set(f"{R}/labels/auto/tau", 0.9),
        _set(f"{R}/detectors", ["pii", "secret"]),
        _set(f"{R}/constraints", [{"when": "pii", "forbid": ["auto"], "redirect": "manuel"}]),
        _set(
            f"{R}/examples",
            [{"text": "calcul", "expect": "auto"}, {"text": "?", "expect": "fallback"}],
        ),
        _set(f"{R}/router", {"type": "keyword"}),
        _set("net/budgets", []),
        _set("net/max_fires", 12),
        _set("net/max_calls", 3),
        _set("net/parallel", False),
        _set("humans", {"lead": {"type": "approve_all"}}),
        _set("description", "full"),
        _set("version", 2),
    ),
    "valid_human_key": _set("human", {"type": "approve_all"}),
    "valid_no_error": _delete(f"{R}/error"),
    "valid_no_routing": _all(
        _delete(R),
        _set(f"{T}/to_review/pre", {"request": 1}),
    ),
    # load_config
    "top_unknown_key": _set("nett", {}),
    "net_not_mapping": _set("net", []),
    "net_unknown_key": _set("net/placess", []),
    "places_empty": _set("net/places", []),
    "places_not_list": _set("net/places", "request"),
    "places_bad_name": _set("net/places", ["request", "9x"]),
    "places_duplicate": _set("net/places", ["request", "request"]),
    "initial_unknown_place": _set("net/initial", {"nowhere": 1}),
    "initial_negative": _set("net/initial", {"request": -1}),
    "terminal_empty": _set("net/terminal", []),
    "terminal_unknown": _set("net/terminal", ["done", "zz", "aa"]),
    "budget_unknown_key": _set("net/budgets", [{"pool": "done", "used": "rejected", "x": 1}]),
    "budget_same_place": _set("net/budgets", [{"pool": "done", "used": "done"}]),
    "budget_unknown_place": _set("net/budgets", [{"pool": "done", "used": "zz"}]),
    "transitions_empty": _set(T, {}),
    "transition_bad_name": _set(f"{T}/9bad", {"pre": {"request": 1}}),
    "transition_unknown_key": _set(f"{T}/go/prio", 1),
    "transition_pre_empty": _set(f"{T}/go/pre", {}),
    "transition_post_unknown_place": _set(f"{T}/go/post", {"zz": 1}),
    "terminal_consumed": _set(f"{T}/approve/pre", {"done": 1}),
    "source_is_terminal": _all(_set(f"{R}/source", "done")),
    "human_and_humans": _all(_set("human", {}), _set("humans", {})),
    "executors_not_mapping": _set("executors", []),
    "executor_spec_not_mapping": _set("executors/worker", "echo"),
    "humans_bad_name": _set("humans", {"9": {}}),
    "detector_unused": _set("detectors", {"mine": {"callable": "m:f"}}),
    "max_fires_zero": _set("net/max_fires", 0),
    "max_calls_negative": _set("net/max_calls", -1),
    "parallel_not_bool": _set("net/parallel", "yes"),
    "non_json_value": _set("description", object()),
    "store_conflict": _all(
        lambda cfg: cfg.update(fan_config()),
        _delete(R),
        _delete("executors"),
        _set(f"{T}/run_b/store", "a"),
    ),
    # _parse_points
    "routing_not_list": _set(R, "tri"),
    "point_not_mapping": _set(R, [1]),
    "point_unknown_key": _set(f"{R}/labelz", {}),
    "point_bad_name": _set(f"{R}/name", "9"),
    "point_source_unknown": _set(f"{R}/source", "zz"),
    "labels_missing": _delete(f"{R}/labels"),
    "labels_empty": _set(f"{R}/labels", {}),
    "label_bad_name": _set(f"{R}/labels", {"a(b": {"transition": "go"}}),
    "label_not_mapping": _set(f"{R}/labels/auto", "go"),
    "label_unknown_key": _set(f"{R}/labels/auto/desc", "x"),
    "label_transition_unknown": _set(f"{R}/labels/auto/transition", "nope"),
    "label_description_not_text": _set(f"{R}/labels/auto/description", 3),
    "label_description_parentheses": _set(f"{R}/labels/auto/description", "a (b)"),
    "label_keywords_not_list": _set(f"{R}/labels/auto/keywords", "calcul"),
    "label_keyword_not_text": _set(f"{R}/labels/auto/keywords", [1]),
    "label_tau_out_of_range": _set(f"{R}/labels/auto/tau", 2),
    "fallback_missing": _delete(f"{R}/fallback"),
    "fallback_unknown": _set(f"{R}/fallback", "nope"),
    "error_unknown": _set(f"{R}/error", "nope"),
    "detectors_bad": _set(f"{R}/detectors", ["9"]),
    "constraint_not_mapping": _set(f"{R}/constraints", ["x"]),
    "constraint_unknown_key": _set(
        f"{R}/constraints", [{"when": "pii", "forbid": ["auto"], "x": 1}]
    ),
    "constraint_when_not_detector": _set(
        f"{R}/constraints", [{"when": "secret", "forbid": ["auto"]}]
    ),
    "constraint_forbid_empty": _set(f"{R}/constraints", [{"when": "pii", "forbid": []}]),
    "constraint_forbid_unknown": _set(f"{R}/constraints", [{"when": "pii", "forbid": ["zz"]}]),
    "constraint_redirect_unknown": _set(
        f"{R}/constraints", [{"when": "pii", "forbid": ["auto"], "redirect": "zz"}]
    ),
    "constraint_redirect_forbidden": _set(
        f"{R}/constraints",
        [
            {"when": "pii", "forbid": ["auto"], "redirect": "manuel"},
            {"when": "pii", "forbid": ["manuel"]},
        ],
    ),
    "example_not_mapping": _set(f"{R}/examples", ["x"]),
    "example_unknown_key": _set(f"{R}/examples", [{"text": "a", "expect": "auto", "x": 1}]),
    "example_expect_unknown": _set(f"{R}/examples", [{"text": "a", "expect": "zz"}]),
    "example_text_not_text": _set(f"{R}/examples", [{"text": 1, "expect": "auto"}]),
    "router_not_mapping": _set(f"{R}/router", "keyword"),
    "conformal_not_text": _set(f"{R}/conformal", 1),
    "conformal_unreadable": _set(f"{R}/conformal", "/nonexistent/calibration.json"),
    "field_bad": _set(f"{R}/field", "9"),
    "tau_bad": _set(f"{R}/tau", -0.5),
    "instruction_not_text": _set(f"{R}/instruction", 3),
    "whitespace_not_bool": _set(f"{R}/whitespace_is_corruption", 1),
    "max_chars_zero": _set(f"{R}/max_chars", 0),
    "point_duplicate_name": _all(_second_point_own_place, _set(f"{R}/1/name", "tri")),
    "point_duplicate_source": _all(_second_point_own_place, _set(f"{R}/1/source", "request")),
    # _classify
    "route_two_points": _all(
        _second_point_own_place,
        _set(f"{R}/1/labels/a/transition", "go"),
    ),
    "route_pre_wrong": _set(f"{T}/go/pre", {"request": 2}),
    "fallback_pre_not_exact": _set(f"{T}/to_review/pre", {"request": 1, "work": 1}),
    "on_failure_without_executor": _set(f"{T}/go/on_failure", "bad_input"),
    "outcomes_without_executor": _set(f"{T}/approve/outcomes", {}),
    "store_without_executor": _set(f"{T}/approve/store", "x"),
    "max_calls_without_executor": _set(f"{T}/approve/max_calls", 1),
    "on_failure_bad_name": _set(f"{T}/execute/on_failure", "9"),
    "on_failure_unknown": _set(f"{T}/execute/on_failure", "nope"),
    "on_failure_self": _set(f"{T}/execute/on_failure", "execute"),
    "on_failure_other_pre": _set(f"{T}/execute/on_failure", "approve"),
    "outcomes_not_mapping": _set(f"{T}/execute/outcomes", []),
    "outcome_bad_name": _set(f"{T}/execute/outcomes", {"9": "execute_failed"}),
    "outcome_already_owned": _all(
        _set(
            f"{T}/execute2",
            {
                "pre": {"work": 1},
                "post": {"done": 1},
                "executor": "worker",
                "outcomes": {"x": "execute_failed"},
            },
        ),
    ),
    "route_and_alternative": _set(f"{T}/execute/outcomes", {"x": "go"}),
    "route_and_alternative_same_pre": _all(
        _set(
            f"{T}/run_req",
            {"pre": {"request": 1}, "post": {"done": 1}, "executor": "worker", "on_failure": "go"},
        ),
    ),
    "route_with_executor": _set(f"{T}/go/executor", "worker"),
    "alternative_with_human": _set(f"{T}/execute_failed/human", "approve"),
    "executor_and_human": _set(f"{T}/execute/human", "approve"),
    "reviewer_without_human": _set(f"{T}/execute/reviewer", "lead"),
    "human_bad_value": _set(f"{T}/approve/human", "maybe"),
    "human_missing_reject": _delete(f"{T}/reject"),
    "human_two_approves": _set(
        f"{T}/approve2", {"pre": {"review": 1}, "post": {"done": 1}, "human": "approve"}
    ),
    "priority_bad": _set(f"{T}/go/priority", "high"),
    "hook_bad": _set(f"{T}/go/hook", "9"),
    "hook_not_text": _set(f"{T}/go/hook", 1),
    "executor_bad_name": _set(f"{T}/execute/executor", "9"),
    "max_calls_bad": _set(f"{T}/execute/max_calls", -1),
    "store_bad": _set(f"{T}/execute/store", "9"),
    "reviewer_bad": _set(f"{T}/approve/reviewer", "9"),
}

FILES = {
    "template": TEMPLATE,
    "example_workflow": EXAMPLES / "workflow.yaml",
    "example_llm": EXAMPLES / "llm" / "workflow.yaml",
    "example_claims": CLAIMS,
}


def _mutated(name: str) -> dict[str, Any]:
    cfg = base_config()
    MUTATIONS[name](cfg)
    return cfg


def _compute() -> dict[str, Any]:
    data: dict[str, Any] = {"mutations": {}, "files": {}, "nets": {}}
    for name in MUTATIONS:
        data["mutations"][name] = _outcome(_mutated(name))
    for name, path in FILES.items():
        data["files"][name] = _outcome(load_yaml(path))
    data["nets"]["fan_sequential"] = _proof(load_config(fan_config(parallel=False)).net)
    data["nets"]["cycle"] = _proof(load_config(cycle_config()).net)
    data["nets"]["template_state_limit_3"] = _proof(load_config(TEMPLATE).net, state_limit=3)
    return data


def _expected() -> dict[str, Any]:
    return json.loads(SNAPSHOT.read_text(encoding="utf-8"))


def _normalize(value: Any) -> Any:
    return json.loads(json.dumps(value, ensure_ascii=False, sort_keys=True))


@pytest.mark.parametrize("name", list(MUTATIONS))
def test_loader_mutation(name):
    assert _normalize(_outcome(_mutated(name))) == _expected()["mutations"][name]


@pytest.mark.parametrize("name", list(FILES))
def test_shipped_files(name):
    assert _normalize(_outcome(load_yaml(FILES[name]))) == _expected()["files"][name]


def test_proof_reports():
    expected = _expected()["nets"]
    assert (
        _normalize(_proof(load_config(fan_config(parallel=False)).net))
        == expected["fan_sequential"]
    )
    assert _normalize(_proof(load_config(cycle_config()).net)) == expected["cycle"]
    assert (
        _normalize(_proof(load_config(TEMPLATE).net, state_limit=3))
        == expected["template_state_limit_3"]
    )


def test_snapshot_has_no_stale_entries():
    expected = _expected()
    assert set(expected["mutations"]) == set(MUTATIONS)
    assert set(expected["files"]) == set(FILES)


if __name__ == "__main__":
    SNAPSHOT.write_text(
        json.dumps(_normalize(_compute()), ensure_ascii=False, indent=1, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    sys.stdout.write(f"written: {SNAPSHOT}\n")
