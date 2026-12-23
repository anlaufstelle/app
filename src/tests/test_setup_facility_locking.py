"""Concurrent transactions preserve the dynamic protection lock order (Refs #2525)."""

from concurrent.futures import ThreadPoolExecutor
from datetime import time
from threading import Event as ThreadEvent

import pytest
from django.db import connection, connections, transaction
from django.test import RequestFactory
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from core.admin.documents import FieldTemplateAdmin
from core.admin_site import anlaufstelle_admin_site
from core.models import FieldTemplate, QuickTemplate, ShiftHandoverNote, TimeFilter
from core.services.case.handover_note import Shift, save_note
from tests._lock_cycle_helpers import Session, run_in_another_session, run_sessions
from tests.test_admin_config_audit import _request
from tests.test_sensitivity_write_locking import run_connection, wait_for_completion_or_lock

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize("first_writer", ["setup", "configuration"])
def test_setup_facility_and_bulk_activation_both_commit(facility, admin_user, monkeypatch, first_writer):
    """A setup rerun must enter the new quick-template gate before its audit lock."""
    from io import StringIO

    from django.core.management import call_command

    from core.models import DocumentType

    DocumentType.objects.create(facility=facility, name="Review contact", slug="kontakt")
    field = FieldTemplate.objects.create(facility=facility, name="Unrelated activation", sensitivity="normal")
    answers = iter([facility.organization.name, facility.name, "review-new-bootstrap-admin"])
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))
    monkeypatch.setattr("getpass.getpass", lambda prompt: "Review-only-strong-password-42")
    audited, resume, started = ThreadEvent(), ThreadEvent(), ThreadEvent()
    pids = {}

    def setup():
        call_command("setup_facility", stdout=StringIO())

    def deactivate():
        admin = FieldTemplateAdmin(FieldTemplate, anlaufstelle_admin_site)
        return admin._bulk_set_active(
            _request(RequestFactory(), admin_user), FieldTemplate.objects.filter(pk=field.pk), is_active=False
        )

    actions = {"setup": setup, "configuration": deactivate}
    second_writer = "configuration" if first_writer == "setup" else "setup"

    def first():
        def pause_after_audit(execute, sql, params, many, context):
            result = execute(sql, params, many, context)
            if sql.startswith('INSERT INTO "core_auditlog"') and not audited.is_set():
                audited.set()
                assert resume.wait(10), "First transaction was not released after its audit insert"
            return result

        with transaction.atomic(), connections["default"].execute_wrapper(pause_after_audit):
            return actions[first_writer]()

    def second():
        pids["changer"] = connections["default"].connection.info.backend_pid
        started.set()
        return actions[second_writer]()

    errors = []
    with ThreadPoolExecutor(max_workers=2) as pool:
        writer = pool.submit(run_connection, first)
        try:
            assert audited.wait(5), "First transaction did not reach its audit insert"
            changer = pool.submit(run_connection, second)
            assert started.wait(5)
            assert wait_for_completion_or_lock(changer, pids["changer"])
        finally:
            resume.set()
        for future in (writer, changer):
            try:
                future.result(timeout=12)
            except Exception as exc:
                errors.append(f"{type(exc).__name__} (SQLSTATE {getattr(exc.__cause__, 'sqlstate', None)}): {exc}")
    if errors:
        pytest.fail("\n".join(errors), pytrace=False)
    field.refresh_from_db()
    assert field.is_active is False
    assert QuickTemplate.objects.for_facility(facility).exists()


def _run_setup(monkeypatch, facility, *, name=None, package=False):
    from io import StringIO

    from django.core.management import call_command

    answers = iter([facility.organization.name, name or facility.name, "early-gate-admin"])
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))
    monkeypatch.setattr("getpass.getpass", lambda prompt: "Test-only-strong-password-42")
    call_command("setup_facility", no_default_package=not package, stdout=StringIO())


def _add_shift(facility):
    return TimeFilter.objects.create(facility=facility, label="Day", start_time=time(0), end_time=time(23, 59))


@pytest.mark.parametrize("has_shifts", [False, True])
@pytest.mark.parametrize("existing_facility", [False, True])
@pytest.mark.parametrize("package", [False, True])
def test_setup_gate_precedes_the_first_write(facility, monkeypatch, existing_facility, package, has_shifts):
    """Without a package and without new shifts the gate stays shared; both cases never take the other one (#3348)."""
    if has_shifts:
        _add_shift(facility)
    with CaptureQueriesContext(connection) as captured:
        _run_setup(monkeypatch, facility, name=None if existing_facility else "New setup facility", package=package)
    queries = [entry["sql"] for entry in captured.captured_queries]
    creates_configuration = package or not (existing_facility and has_shifts)
    exclusive, shared = "pg_advisory_xact_lock(2525", "pg_advisory_xact_lock_shared(2525"
    gate_sql, other_gate_sql = (exclusive, shared) if creates_configuration else (shared, exclusive)
    gates = [index for index, sql in enumerate(queries) if gate_sql in sql]
    writes = [index for index, sql in enumerate(queries) if sql.startswith(("INSERT", "UPDATE", "DELETE"))]
    assert gates and writes, queries
    assert gates[0] < writes[0], queries
    assert any('INSERT INTO "core_timefilter"' in sql for sql in queries) is not (existing_facility and has_shifts)
    if not package:
        assert not any(other_gate_sql in sql for sql in queries), queries


def _save_day_note(facility, user):
    return save_note(facility, Shift(timezone.localdate(), None), user, "Note of the whole day") and "saved"


def test_a_reader_does_not_miss_the_shifts_a_setup_without_package_creates(facility, staff_user, monkeypatch):
    """A note of the whole day exists only without shifts; it must not pass while the first ones are on their way."""
    results = run_sessions(
        Session(
            "setup",
            lambda: _run_setup(monkeypatch, facility),
            park_after=lambda sql, params: sql.startswith('INSERT INTO "core_timefilter"'),
        ),
        Session("note", lambda: _save_day_note(facility, staff_user)),
    )

    assert results["setup"] is None
    assert "Schichten konfiguriert" in results["note"]
    assert TimeFilter.objects.for_facility(facility).exists()
    assert not ShiftHandoverNote.objects.exists()


def test_a_setup_without_new_shifts_does_not_stop_the_operation(facility, staff_user, monkeypatch):
    shift = Shift(timezone.localdate(), _add_shift(facility))
    setup = Session(
        "setup",
        lambda: _run_setup(monkeypatch, facility),
        park_after=lambda sql, params: sql.startswith('INSERT INTO "core_user"'),
    )
    setup_was_running = []

    def write_note():
        save_note(facility, shift, staff_user, "Written meanwhile")
        setup_was_running.append(setup.parked.is_set() and not setup.resume.is_set())

    results = run_sessions(setup, Session("note", write_note))

    assert results == {"setup": None, "note": None}
    assert setup_was_running == [True]


def test_shifts_deleted_before_the_shared_gate_restart_the_setup(facility, monkeypatch):
    """The setup never upgrades its shared gate: it ends the transaction and starts again with the exclusive one."""
    shift = _add_shift(facility)
    deleted = []

    def delete_before_the_gate(execute, sql, params, many, context):
        if "pg_advisory_xact_lock_shared(2525" in sql and not deleted:
            deleted.append(run_in_another_session(lambda: TimeFilter.objects.filter(pk=shift.pk).delete()[0]))
        return execute(sql, params, many, context)

    with CaptureQueriesContext(connection) as captured, connection.execute_wrapper(delete_before_the_gate):
        _run_setup(monkeypatch, facility)

    assert deleted == [1]
    steps = [
        step
        for entry in captured.captured_queries
        for step in ("lock_shared(2525", "ROLLBACK", "lock(2525", 'INSERT INTO "core_timefilter"', "COMMIT")
        if step in entry["sql"] and "SAVEPOINT" not in entry["sql"]
    ]
    assert list(dict.fromkeys(steps)) == [
        "lock_shared(2525",
        "ROLLBACK",
        "lock(2525",
        'INSERT INTO "core_timefilter"',
        "COMMIT",
    ]
    assert TimeFilter.objects.for_facility(facility).filter(is_active=True).exists()


def test_setup_retries_when_another_transaction_creates_the_facility(facility, monkeypatch):
    from io import StringIO

    from django.core.management import call_command

    from core.models import AuditLog, Facility, User

    name = "Concurrently created facility"
    answers = iter([facility.organization.name, name, "concurrent-setup-admin"])
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))
    monkeypatch.setattr("getpass.getpass", lambda prompt: "Test-only-strong-password-42")
    gate_ids = []
    with ThreadPoolExecutor(max_workers=1) as pool:

        def create_after_first_gate(execute, sql, params, many, context):
            result = execute(sql, params, many, context)
            if "pg_advisory_xact_lock(2525" in sql:
                gate_ids.append(params[0])
                if len(gate_ids) == 1:
                    pool.submit(
                        run_connection,
                        lambda: Facility.objects.create(organization=facility.organization, name=name),
                    ).result(timeout=12)
            return result

        with connection.execute_wrapper(create_after_first_gate):
            call_command("setup_facility", stdout=StringIO())
    created = Facility.objects.get(name=name)
    assert gate_ids[0] != str(created.pk)
    assert gate_ids[1] == str(created.pk)
    assert User.objects.get(username="concurrent-setup-admin").facility_id == created.pk
    assert AuditLog.objects.filter(facility=created, action=AuditLog.Action.USER_CREATED).count() == 1
    assert QuickTemplate.objects.for_facility(created).exists()
