"""Package logger: a ``NullHandler`` only, records propagate to the application."""

from __future__ import annotations

import logging

import petri_decide  # noqa: F401  (import installs the handler)


def test_package_logger_has_a_null_handler_only():
    logger = logging.getLogger("petri_decide")
    assert any(isinstance(h, logging.NullHandler) for h in logger.handlers)
    assert all(isinstance(h, logging.NullHandler) for h in logger.handlers)
    assert logger.propagate


def test_records_reach_the_application(caplog):
    with caplog.at_level(logging.INFO, logger="petri_decide"):
        logging.getLogger("petri_decide.routing.gliner").info("hello")
    assert [r.name for r in caplog.records] == ["petri_decide.routing.gliner"]
