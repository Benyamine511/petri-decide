"""Second round of 0.5.1 (SecOps N3/M3): ``force`` no longer disables the signature check.

``force_config`` accepts a modified configuration only; ``accept_unsigned`` accepts an
unsigned 0.5.0 checkpoint (``checkpoint@1``), and only without audit key: with a key,
the downgrade to ``@1`` is always refused. Without key, resuming warns that the
checkpoint integrity is not guaranteed.
"""

import secrets
import warnings

import pytest

from helpers import TEMPLATE, load_yaml
from petri_decide import CheckpointError, MemoryCheckpointStore, Orchestrator, errors
from petri_decide.cli import _parser as build_parser

COMPLEX = "Compare les offres A et B et recommande la meilleure."
KEY = secrets.token_hex(32)
# getattr: each test fails on its own before the fix (no collection error).
CheckpointIntegrityWarning = getattr(errors, "CheckpointIntegrityWarning", type(None))


class Crash(BaseException):
    """Abrupt stop (not an Exception: nothing catches it)."""


def crashing_llm(task):
    raise Crash()


def ok_llm(task):
    task.charge(1)
    return "ok"


def _crashed(store, **options):
    with pytest.raises(Crash):
        Orchestrator(TEMPLATE, executors={"llm": crashing_llm}, checkpoints=store, **options).run(
            COMPLEX, run_id="victim"
        )


def _downgrade(store):
    """Rewrite the checkpoint as an unsigned 0.5.0 one (the SecOps attack)."""
    saved = store.load("victim")
    saved["format"] = "petri-decide/checkpoint@1"
    saved.pop("mac", None)
    store.save("victim", saved)


def _changed_config():
    changed = load_yaml(TEMPLATE)
    changed["routing"]["tau"] = 0.55
    return changed


def test_force_config_accepts_a_modified_configuration():
    store = MemoryCheckpointStore()
    _crashed(store, audit_key=KEY)
    orch = Orchestrator(
        _changed_config(), executors={"llm": ok_llm}, checkpoints=store, audit_key=KEY
    )
    with pytest.raises(CheckpointError, match="force_config"):
        orch.resume("victim")
    assert orch.resume("victim", force_config=True).final_state == "deployed"


@pytest.mark.parametrize(
    "options", [{}, {"force_config": True}, {"accept_unsigned": True}, {"force": True}]
)
def test_downgrade_to_v1_is_refused_with_a_key(options):
    store = MemoryCheckpointStore()
    _crashed(store, audit_key=KEY)
    _downgrade(store)
    orch = Orchestrator(TEMPLATE, executors={"llm": ok_llm}, checkpoints=store, audit_key=KEY)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        with pytest.raises(CheckpointError, match="unsigned"):
            orch.resume("victim", **options)


def test_force_alone_no_longer_accepts_an_unsigned_checkpoint_without_key():
    store = MemoryCheckpointStore()
    _crashed(store, audit_key_env=None)
    _downgrade(store)
    orch = Orchestrator(TEMPLATE, executors={"llm": ok_llm}, checkpoints=store, audit_key_env=None)
    with pytest.warns(DeprecationWarning, match="force_config"):
        with pytest.raises(CheckpointError, match="accept_unsigned"):
            orch.resume("victim", force=True)
    with pytest.raises(CheckpointError, match="accept_unsigned"):
        orch.resume("victim", force_config=True)


def test_accept_unsigned_resumes_a_v1_checkpoint_without_key_with_a_warning():
    store = MemoryCheckpointStore()
    _crashed(store, audit_key_env=None)
    _downgrade(store)
    orch = Orchestrator(TEMPLATE, executors={"llm": ok_llm}, checkpoints=store, audit_key_env=None)
    with pytest.warns(CheckpointIntegrityWarning, match="not guaranteed"):
        assert orch.resume("victim", accept_unsigned=True).final_state == "deployed"


def test_resume_without_key_warns_that_integrity_is_not_guaranteed():
    store = MemoryCheckpointStore()
    _crashed(store, audit_key_env=None)
    orch = Orchestrator(TEMPLATE, executors={"llm": ok_llm}, checkpoints=store, audit_key_env=None)
    with pytest.warns(CheckpointIntegrityWarning, match="integrity is not guaranteed"):
        assert orch.resume("victim").final_state == "deployed"


def test_resume_with_a_key_does_not_warn():
    store = MemoryCheckpointStore()
    _crashed(store, audit_key=KEY)
    orch = Orchestrator(TEMPLATE, executors={"llm": ok_llm}, checkpoints=store, audit_key=KEY)
    with warnings.catch_warnings():
        warnings.simplefilter("error", CheckpointIntegrityWarning)
        assert orch.resume("victim").final_state == "deployed"


def test_force_deprecated_still_accepts_a_modified_configuration():
    store = MemoryCheckpointStore()
    _crashed(store, audit_key=KEY)
    orch = Orchestrator(
        _changed_config(), executors={"llm": ok_llm}, checkpoints=store, audit_key=KEY
    )
    with pytest.warns(DeprecationWarning, match="force_config"):
        assert orch.resume("victim", force=True).final_state == "deployed"


def test_cli_resume_has_separate_options():
    parser = build_parser()
    args = parser.parse_args(
        ["resume", "w.yaml", "r", "--checkpoints", "c", "--force-config", "--accept-unsigned"]
    )
    assert args.force_config and args.accept_unsigned
    help_text = parser._subparsers._group_actions[0].choices["resume"].format_help()
    assert "--force-config" in help_text and "--accept-unsigned" in help_text
    assert "unsigned" in help_text
