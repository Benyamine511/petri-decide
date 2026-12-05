"""Human review: policies, one reviewer per level, safe defaults."""

import pytest

from helpers import CLAIMS, CLAIMS_DIR, base_config, load_yaml
from petri_decide import (
    ApproveAll,
    ConfigError,
    Interactive,
    Orchestrator,
    RejectAll,
    RejectIfMatches,
    Task,
)
from petri_decide.human import build_policy


def view(text="texte", output=None):
    task = Task("r", text)
    task.output = output
    return task.view("revue", 0)[0]


def test_policies():
    assert ApproveAll()(view()) is True
    assert RejectAll()(view()) is False
    policy = RejectIfMatches("(?i)fraude")
    assert policy(view("FRAUDE avérée")) is False
    assert policy(view("ok", output="soupçon de fraude")) is False
    assert policy(view("ok")) is True
    with pytest.raises(ConfigError, match="invalid regular expression"):
        RejectIfMatches("(")


def test_interactive():
    shown = []
    assert (
        Interactive(ask=lambda prompt: "oui", show=shown.append)(view("demande", output="sortie"))
        is True
    )
    assert Interactive(ask=lambda prompt: "", show=shown.append)(view()) is False
    assert any("demande" in s for s in shown) and any("sortie" in s for s in shown)


def test_build_policy():
    assert isinstance(build_policy("x", {"type": "approve_all"}), ApproveAll)
    assert isinstance(build_policy("x", {"type": "reject_all"}), RejectAll)
    assert isinstance(build_policy("x", {"type": "interactive"}), Interactive)
    assert isinstance(
        build_policy("x", {"type": "reject_if_matches", "pattern": "a"}), RejectIfMatches
    )
    for spec, message in (
        ({"type": "reject_if_matches"}, "pattern"),
        ({"type": "approve_all", "pattern": "a"}, "unknown"),
        ({"type": "magic"}, "unknown"),
    ):
        with pytest.raises(ConfigError, match=message):
            build_policy("x", spec)


def test_each_reviewer_has_its_own_policy():
    orch = Orchestrator(CLAIMS)
    arson = orch.run("Incendie criminel du garage.", data={"montant": 8000})
    assert arson.final_state == "closed" and arson.path[-1] == "expert_ko"
    theft = orch.run("Vol de nuit, aucun témoin.", data={"montant": 15000})
    # 0.7.0: the manager's approval is followed by the payment itself.
    assert theft.path[-3:] == ("over_limit", "manager_ok", "pay_approved")


def test_named_reviewer_without_policy_is_refused():
    raw = load_yaml(CLAIMS)
    del raw["humans"]["manager"]
    with pytest.raises(ConfigError, match="manager"):
        Orchestrator(_with_base(raw))


def _with_base(raw):
    from petri_decide import load_config

    return load_config(raw, base_dir=CLAIMS_DIR)


def test_single_policy_or_mapping():
    orch = Orchestrator(CLAIMS, human=RejectAll())
    assert orch.run("Contestation du montant.", data={"montant": 100}).final_state == "closed"
    with pytest.raises(ConfigError, match="unknown"):
        Orchestrator(CLAIMS, human={"nobody": ApproveAll()})


def test_legacy_human_key_and_default_reviewer():
    cfg = base_config()
    cfg["human"] = {"type": "reject_all"}
    assert Orchestrator(cfg).run("une plainte").final_state == "rejected"
    assert (
        Orchestrator(base_config()).run("une plainte").final_state == "done"
    )  # approve_all by default
