"""Let real transactions meet at the locks that close a cycle (Refs #3331).

Every :class:`Session` runs its job in a thread on its own PostgreSQL
connection and may park once, right after or right before a statement it
executes. :func:`run_sessions` starts the sessions one after another and
releases the parked ones in the requested order. Each step waits for an
observation (parked, waiting for a lock in ``pg_locks``, or finished), never
for a fixed time.

The result does not depend on one particular correction: a session that takes
its locks earlier than today waits before its parking position instead of
reaching it, and the run goes on.

No run can hang: ``lock_timeout`` and ``statement_timeout`` bound every
statement, and the parking, the observation and the threads have deadlines of
their own. ``lock_timeout`` is far above ``deadlock_timeout`` (1 s), so
PostgreSQL reports a cycle as ``40P01`` before the limit applies.
"""

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from django.db import DatabaseError, connection, connections

LOCK_TIMEOUT = "20s"
STATEMENT_TIMEOUT = "30s"
WAIT_DEADLINE = 25
JOIN_TIMEOUT = 60

DEADLOCK = "deadlock"


@dataclass
class Session:
    """One side of a race; *park_after* and *park_before* select a statement by its SQL and parameters."""

    name: str
    job: Callable[[], object]
    park_after: Callable[[str, object], bool] | None = None
    park_before: Callable[[str, object], bool] | None = None
    # Superuser setting. The session whose check runs last finds the cycle and is the one that is aborted.
    deadlock_timeout: str | None = None
    pid: int | None = None
    result: object = None
    parked: threading.Event = field(default_factory=threading.Event)
    resume: threading.Event = field(default_factory=threading.Event)
    finished: threading.Event = field(default_factory=threading.Event)


def describe(exc):
    sqlstate = getattr(getattr(exc, "__cause__", None), "sqlstate", None)
    return DEADLOCK if sqlstate == "40P01" else f"{type(exc).__name__}:{sqlstate}:{exc}"


def limit_session(deadlock_timeout=None):
    """Bound every statement of the current connection and return its backend pid."""
    with connection.cursor() as cursor:
        cursor.execute("SET lock_timeout = %s", [LOCK_TIMEOUT])
        cursor.execute("SET statement_timeout = %s", [STATEMENT_TIMEOUT])
        if deadlock_timeout is not None:
            cursor.execute("SET deadlock_timeout = %s", [deadlock_timeout])
        cursor.execute("SELECT pg_backend_pid()")
        return cursor.fetchone()[0]


def waits_for_a_lock(pid):
    with connection.cursor() as cursor:
        cursor.execute("SELECT EXISTS (SELECT 1 FROM pg_locks WHERE pid = %s AND NOT granted)", [pid])
        return cursor.fetchone()[0]


def wait_until(predicate, message):
    deadline = time.monotonic() + WAIT_DEADLINE
    while not predicate():
        assert time.monotonic() < deadline, message
        time.sleep(0.02)


def run_in_another_session(job):
    """Run *job* to its end on a connection of its own and return its result or its described error."""
    outcome = {}

    def target():
        try:
            limit_session()
            outcome["result"] = job()
        except Exception as exc:  # noqa: BLE001 - the caller asserts the outcome
            outcome["result"] = describe(exc)
        finally:
            connections.close_all()

    thread = threading.Thread(target=target, name="another session")
    thread.start()
    thread.join(timeout=JOIN_TIMEOUT)
    assert not thread.is_alive(), "the other session hung"
    return outcome["result"]


def _run(session):
    first_error = []

    def park():
        session.parked.set()
        assert session.resume.wait(timeout=WAIT_DEADLINE), f"{session.name} was not released"

    def observe(execute, sql, params, many, context):
        if session.park_before and not session.parked.is_set() and session.park_before(sql, params):
            park()
        try:
            result = execute(sql, params, many, context)
        except DatabaseError as exc:
            # The first database error is the outcome, also if the cleanup after it fails as well.
            first_error.append(exc)
            raise
        if session.park_after and not session.parked.is_set() and session.park_after(sql, params):
            park()
        return result

    try:
        session.pid = limit_session(session.deadlock_timeout)
        with connection.execute_wrapper(observe):
            session.result = session.job()
    except Exception as exc:  # noqa: BLE001 - the caller asserts the outcome
        session.result = describe(first_error[0] if first_error else exc)
    finally:
        session.finished.set()
        connections.close_all()


def run_sessions(*sessions, release=None):
    """Start *sessions* in order, release the parked ones in the order *release*; return the results by name."""

    def settled(session):
        return session.finished.is_set() or (session.pid is not None and waits_for_a_lock(session.pid))

    threads = []
    try:
        for session in sessions:
            thread = threading.Thread(target=_run, args=(session,), name=session.name)
            threads.append(thread)
            thread.start()
            wait_until(
                lambda session=session: session.parked.is_set() or settled(session),
                f"{session.name} neither parked, waited nor finished",
            )
        by_name = {session.name: session for session in sessions}
        for name in release or [session.name for session in sessions]:
            session = by_name[name]
            session.resume.set()
            wait_until(lambda session=session: settled(session), f"{name} neither waited nor finished")
    finally:
        for session in sessions:
            session.resume.set()
        for thread in threads:
            thread.join(timeout=JOIN_TIMEOUT)
    assert not any(thread.is_alive() for thread in threads), f"hung: {[(s.name, s.result) for s in sessions]}"
    return {session.name: session.result for session in sessions}
