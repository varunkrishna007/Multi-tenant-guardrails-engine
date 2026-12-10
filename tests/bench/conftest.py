"""Shared fixtures for the benchmark tests."""

import logging

import pytest


@pytest.fixture(autouse=True)
def _restore_logging():
    """The finbench runner switches off warnings for its whole process (``logging.disable``).
    Tests call it in-process, so undo that after each one: otherwise later tests that check a
    warning or a log line fail depending on the order they run in."""
    yield
    logging.disable(logging.NOTSET)
