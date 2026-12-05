"""Output guard (0.7.0): what executors produce is inspected before it is kept or passed on.

Red on 0.6.1: an e-mail address returned by an executor ended in ``result.output``,
``result.outputs``, the data of the next steps and the checkpoint; the egress guard only
checked what was about to be **sent** to a model. Rules checked:

* ``output_guard`` (root key) inspects the output of every executor (local or remote)
  with its detectors (default ``pii`` and ``secret``), recursively (text, dictionaries,
  lists, objects), before it is stored or passed on;
* policies: ``block`` (a failure, without content, ``on_failure``), ``redact`` (each
  flagged value replaced, structure kept), ``review`` (the business outcome declared for
  it, proven by ``verify``), ``allow``; per transition with ``output_policy``;
* what cannot be inspected is blocked, even with ``redact``;
* ``output_schema`` validates a business output (Pydantic model or callable), without
  copying the values into the error;
* error messages holding personal data or secrets are withheld from ``result.errors``
  and the checkpoints; nothing leaks into the result, the audit, the checkpoint or the
  logs.
"""

from __future__ import annotations

import copy
import dataclasses
import json
import logging

import pytest

import petri_decide
from helpers import TEMPLATE, load_yaml
from petri_decide import (
    ConfigError,
    ExecutionError,
    FileCheckpointStore,
    JsonlAuditSink,
    Orchestrator,
    Outcome,
    load_config,
    verify_net,
)

EMAIL = "jean.dupont@exemple.fr"
IBAN = "FR7630006000011234567890189"
TOKEN = "sk-proj-" + "a1B2c3D4e5F6g7H8i9J0" * 2  # shape of an API key, not a real one
SIMPLE = "Résume ce paragraphe."


def reference(**guard):
    config = load_yaml(TEMPLATE)
    config.pop("output_guard")  # the reference workflow declares one since 0.7.0
    if guard:
        config["output_guard"] = guard
    return config


def local(fn):
    fn.sends_to_llm = False
    return fn


def run(config, output, **options):
    @local
    def agent(task):
        return output() if callable(output) else output

    return Orchestrator(config, executors={"agent": agent}, **options).run(SIMPLE, run_id="r1")


def test_without_output_guard_nothing_changes_but_verify_says_so():
    result = run(reference(), {"client": EMAIL})
    assert result.output == {"client": EMAIL}  # 0.6.1 behavior, kept
    report = Orchestrator(reference()).verify(smoke=False)
    assert any("output_guard" in w for w in report.warnings)


def test_a_blocked_output_is_a_failure_and_leaks_nowhere(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    config = reference(policy="block")
    audit = tmp_path / "audit.jsonl"
    with JsonlAuditSink(audit) as sink:
        result = run(
            config,
            {"client": {"contact": EMAIL}},
            audit=sink,
            checkpoints=FileCheckpointStore(tmp_path / "ck"),
        )
    assert result.final_state == "failed" and result.output is None
    assert "run_simple" not in result.outputs and EMAIL not in json.dumps(result.to_dict())
    assert "output guard" in result.errors[-1] and "pii" in result.errors[-1]
    for path in (audit, *(tmp_path / "ck").glob("*.json")):
        assert EMAIL not in path.read_text(encoding="utf-8")
    assert EMAIL not in caplog.text


def test_nested_values_are_redacted_and_the_rest_is_kept():
    @dataclasses.dataclass
    class Contact:
        name: str
        phone: str

    output = {
        "summary": "Client satisfait",
        "contacts": [{"mail": EMAIL, "ok": True}, Contact("Dupont", "06 12 34 56 78")],
        "account": {"iban": IBAN, "amount": 120},
        "key": TOKEN,
    }
    result = run(reference(policy="redact"), output)
    assert result.final_state == "deployed"
    text = json.dumps(result.to_dict(), ensure_ascii=False)
    for secret in (EMAIL, IBAN, TOKEN, "06 12 34 56 78"):
        assert secret not in text
    assert result.output["summary"] == "Client satisfait"
    assert result.output["contacts"][0] == {"mail": "[redacted]", "ok": True}
    assert result.output["contacts"][1] == {"name": "Dupont", "phone": "[redacted]"}
    assert result.output["account"] == {"iban": "[redacted]", "amount": 120}
    assert result.output["key"] == "[redacted]"


@pytest.mark.parametrize("policy", ["block", "redact"])
def test_what_cannot_be_inspected_is_blocked(policy):
    class Opaque:
        __slots__ = ()

    for output in (lambda: (x for x in [EMAIL]), Opaque):
        result = run(reference(policy=policy), output)
        assert result.final_state == "failed" and result.output is None
        assert "uninspectable" in result.errors[-1]


def test_a_secret_is_detected_like_personal_data():
    detect = petri_decide.routing.detectors.BUILTIN_DETECTORS["secret"]
    for text in (
        f"export OPENAI_API_KEY={TOKEN}",
        "AKIA" + "ABCDEFGHIJKLMNOP",
        "-----BEGIN RSA PRIVATE KEY-----\nMIIEow...",
        "ghp_" + "a" * 36,
        "xoxb-" + "1234567890-abcdefghij",
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U",
    ):
        assert detect(text), text
    for text in ("Le token de session expire dans 30 minutes", "sk-1", "Clé API à renouveler"):
        assert not detect(text), text


def test_review_routes_to_its_declared_outcome():
    config = reference(policy="review")
    with pytest.raises(ConfigError, match="review"):
        load_config(config)  # the executors have no "review" outcome
    tr = config["net"]["transitions"]
    config["net"]["places"].append("output_review")
    config["net"]["terminal"].append("output_review")
    for name in ("run_simple", "run_llm"):
        tr[name]["outcomes"] = {"review": f"{name}_review"}
        tr[f"{name}_review"] = {"pre": dict(tr[name]["pre"]), "post": {"output_review": 1}}
    assert verify_net(load_config(config).net).ok
    result = run(config, {"client": EMAIL})
    assert result.final_state == "output_review" and result.path[-1] == "run_simple_review"


def test_a_transition_can_allow_its_output():
    config = reference(policy="block")
    config["net"]["transitions"]["run_simple"]["output_policy"] = "allow"
    assert run(config, {"client": EMAIL}).output == {"client": EMAIL}
    with pytest.raises(ConfigError, match="output_policy"):
        bad = copy.deepcopy(config)
        bad["net"]["transitions"]["approve"]["output_policy"] = "allow"
        load_config(bad)
    with pytest.raises(ConfigError, match="policy"):
        load_config(reference(policy="maybe"))


def test_an_output_schema_validates_without_copying_the_values(tmp_path):
    (tmp_path / "schemas.py").write_text(
        "from pydantic import BaseModel\n"
        "class Summary(BaseModel):\n"
        "    title: str\n"
        "    words: int\n"
        "def short(output):\n"
        "    return len(output.get('title', '')) < 20\n",
        encoding="utf-8",
    )
    config = reference(policy="block")
    config["net"]["transitions"]["run_simple"]["output_schema"] = "schemas:Summary"
    loaded = load_config(config, base_dir=tmp_path)

    def go(output):
        return Orchestrator(loaded, executors={"agent": local(lambda task: output)}).run(SIMPLE)

    assert go({"title": "Résumé", "words": 12}).final_state == "deployed"
    bad = go({"title": "Résumé secret-value", "words": "beaucoup"})
    assert bad.final_state == "failed" and "Summary" in bad.errors[-1]
    assert "secret-value" not in bad.errors[-1] and "beaucoup" not in bad.errors[-1]
    config["net"]["transitions"]["run_simple"]["output_schema"] = "schemas:short"
    loaded = load_config(config, base_dir=tmp_path)
    assert go({"title": "x" * 30}).final_state == "failed"


def test_error_messages_with_personal_data_are_withheld(tmp_path):
    @local
    def agent(task):
        raise ExecutionError(f"refused for {EMAIL} with key {TOKEN}")

    store = FileCheckpointStore(tmp_path / "ck")
    result = Orchestrator(
        reference(policy="block"), executors={"agent": agent}, checkpoints=store
    ).run(SIMPLE, run_id="e1")
    assert result.final_state == "failed"
    assert EMAIL not in result.errors[-1] and TOKEN not in result.errors[-1]
    assert "withheld" in result.errors[-1] and "ExecutionError" in result.errors[-1]
    assert EMAIL not in (tmp_path / "ck" / "e1.json").read_text(encoding="utf-8")


def test_business_outcomes_are_inspected_too():
    config = reference(policy="block")
    tr = config["net"]["transitions"]
    tr["run_simple"]["outcomes"] = {"later": "simple_later"}
    tr["simple_later"] = {"pre": {"simple": 1}, "post": {"pending_review": 1}}
    result = run(config, lambda: Outcome("later", {"client": EMAIL}))
    assert result.final_state == "failed" and EMAIL not in json.dumps(result.to_dict())
