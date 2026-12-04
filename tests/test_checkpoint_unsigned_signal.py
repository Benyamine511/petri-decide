"""Third round of 0.5.1 (SecOps R2-3): a keyless resume is signalled clearly.

Without audit key, the checkpoint ``mac`` is a plain SHA-256: anyone who can write the
store can alter a ``checkpoint@2`` and recompute it. Such a resume cannot be refused
without breaking keyless use, so it is signalled clearly (run, risk, and how to refuse
it), and ``require_audit_key=True`` (CLI ``--require-audit-key``) is the opt-in strict
mode that refuses it.
"""

import logging

import pytest

from helpers import TEMPLATE
from petri_decide import ConfigError, MemoryCheckpointStore, Orchestrator
from petri_decide.audit import AuditHasher
from petri_decide.errors import CheckpointIntegrityWarning

COMPLEX = "Compare les offres A et B et recommande la meilleure."


class Crash(BaseException):
    """Abrupt stop (not an Exception: nothing catches it)."""


def crashing_llm(task):
    raise Crash()


def ok_llm(task):
    task.charge(1)
    return "ok"


def _tampered_store():
    """A keyless checkpoint altered by whoever can write the store, mac recomputed."""
    store = MemoryCheckpointStore()
    with pytest.raises(Crash):
        Orchestrator(
            TEMPLATE, executors={"llm": crashing_llm}, checkpoints=store, audit_key_env=None
        ).run(COMPLEX, run_id="r23-run")
    saved = store.load("r23-run")
    saved["calls"] = 0  # e.g. reset the budget already spent
    saved.pop("mac")
    saved["mac"] = AuditHasher(None).checkpoint_mac(saved)
    store.save("r23-run", saved)
    return store


def test_a_tampered_keyless_checkpoint_resume_names_the_run_and_the_risk(caplog):
    orch = Orchestrator(
        TEMPLATE, executors={"llm": ok_llm}, checkpoints=_tampered_store(), audit_key_env=None
    )
    with caplog.at_level(logging.WARNING), pytest.warns(CheckpointIntegrityWarning) as seen:
        assert orch.resume("r23-run").final_state == "deployed"
    message = str(seen[0].message)
    assert "'r23-run'" in message
    assert "would not be detected" in message
    assert "require_audit_key=True" in message and "--require-audit-key" in message
    assert any("would not be detected" in r.getMessage() for r in caplog.records)


def test_require_audit_key_is_the_strict_mode_that_refuses_a_keyless_resume():
    store = _tampered_store()
    with pytest.raises(ConfigError, match="require_audit_key"):
        Orchestrator(
            TEMPLATE,
            executors={"llm": ok_llm},
            checkpoints=store,
            audit_key_env=None,
            require_audit_key=True,
        )


def test_cli_resume_offers_the_strict_mode():
    from petri_decide.cli import _parser

    help_text = _parser()._subparsers._group_actions[0].choices["resume"].format_help()
    assert "--require-audit-key" in help_text
