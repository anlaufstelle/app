"""Recognise a transaction PostgreSQL aborted to break a lock cycle (Refs #3359)."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from django.core.management.base import CommandError
from django.db import OperationalError


def is_deadlock(exc: BaseException) -> bool:
    """Tell whether PostgreSQL aborted the statement because two transactions waited for each other (``40P01``).

    Decided by the SQLSTATE; the text of the message depends on ``lc_messages`` of the server.
    """
    return isinstance(exc, OperationalError) and getattr(exc.__cause__, "sqlstate", None) == "40P01"


@contextmanager
def command_error_on_deadlock(message: str) -> Iterator[None]:
    """End a management command with *message* instead of a traceback; every other error passes."""
    try:
        yield
    except OperationalError as exc:
        if not is_deadlock(exc):
            raise
        raise CommandError(message) from exc
