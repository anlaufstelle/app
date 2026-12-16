"""Lock order of the person anonymisation and the audit prune (Refs #3258).

Every regular audit writer takes the chain lock of its facility first and
then ``ROW EXCLUSIVE`` on ``core_auditlog``; a writer of event documentation
inserts its ``core_eventhistory`` row before both (``create_event``). The
trigger bypass takes ``SHARE ROW EXCLUSIVE`` on every table it opens.

The anonymisation used to open all three append-only triggers for its
history redaction and so locked ``core_auditlog`` before the chain lock of
its own audit row; the prune opened ``core_eventhistory`` after taking the
chain lock. Both inversions closed a cycle with a regular writer, which
PostgreSQL resolved with ``40P01`` after ``deadlock_timeout``.

The tests below run the real paths on separate PostgreSQL connections and
make them meet at exactly the lock that closed the cycle. Pauses are bounded
and released by observation (``pg_locks``), never by a bare ``sleep``.
"""

import logging
import threading
import time
from contextlib import contextmanager
from datetime import timedelta

import pytest
from django.db import OperationalError, connection, connections, transaction
from django.urls import reverse
from django.utils import timezone

from core.models import AuditLog, Client, DocumentType, Event, Facility, OfflineClientRevocation, Settings, User
from core.models.event_history import EventHistory
from core.retention import audit_pruning
from core.retention.audit_pruning import prune_auditlog
from core.services.audit import audit_event
from core.services.audit import chain as chain_module
from core.services.audit.chain import advisory_lock_name, verify_chain
from core.services.client import anonymize_client_now, anonymize_eligible_soft_deleted_clients
from core.services.client import main as client_main
from core.services.events import create_event
from core.services.system import current_connection_owns

pytestmark = pytest.mark.postgres

# Long enough that ``deadlock_timeout`` (1 s) always decides first, short
# enough that a regression cannot hang the run.
_LOCK_TIMEOUT = "20s"
_JOIN_TIMEOUT = 60
_WAIT_DEADLINE = 30

_ANONYMISATION = "anonymisation"
_WRITER = "writer"
_PRUNE = "prune"
_ANONYMISED_LOG = "client_anonymized"
_DEFERRED_LOG = "eventhistory_redaction_deferred"
_CLIENT_LOGGER = "core.services.client.main"


def _session_pid():
    with connection.cursor() as cur:
        cur.execute("SET lock_timeout = %s", [_LOCK_TIMEOUT])
        cur.execute("SELECT pg_backend_pid()")
        return cur.fetchone()[0]


def _is_waiting_for_lock(pid):
    """Live view: ``pg_locks`` is not cached per transaction (``pg_stat_activity`` is)."""
    with connection.cursor() as cur:
        cur.execute("SELECT EXISTS (SELECT 1 FROM pg_locks WHERE pid = %s AND NOT granted)", [pid])
        return cur.fetchone()[0]


def _is_waiting_for_advisory_lock(pid):
    with connection.cursor() as cur:
        cur.execute(
            "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE pid = %s AND NOT granted AND locktype = 'advisory')", [pid]
        )
        return cur.fetchone()[0]


def _wait_until(predicate):
    deadline = time.monotonic() + _WAIT_DEADLINE
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


def _table_locks(mode):
    """Tables the current backend holds in *mode*."""
    with connection.cursor() as cur:
        cur.execute(
            "SELECT c.relname FROM pg_locks AS l JOIN pg_class AS c ON c.oid = l.relation "
            "WHERE l.pid = pg_backend_pid() AND l.granted AND l.mode = %s",
            [mode],
        )
        return {row[0] for row in cur.fetchall()}


def _describe(exc):
    sqlstate = getattr(getattr(exc, "__cause__", None), "sqlstate", None)
    return "deadlock" if sqlstate == "40P01" else f"{type(exc).__name__}:{sqlstate}"


def _trashed_person_with_history(facility, staff_user, doc_type, admin_user):
    person = Client.objects.create(
        facility=facility,
        contact_stage=Client.ContactStage.IDENTIFIED,
        pseudonym="Lock-Order-Person",
        created_by=staff_user,
    )
    create_event(
        facility=facility,
        user=staff_user,
        document_type=doc_type,
        occurred_at=timezone.now(),
        data_json={"dauer": 5, "notiz": "Klartext-Notiz"},
        client=person,
    )
    person.soft_delete(user=admin_user)
    return person


def _make_eligible_for_the_sweep(facility, person):
    settings_obj, _created = Settings.objects.get_or_create(facility=facility)
    Client.objects.filter(pk=person.pk).update(
        deleted_at=timezone.now() - timedelta(days=settings_obj.client_trash_days + 1)
    )


def _run_anonymisation(entry, facility, person, admin_user):
    if entry == "now":
        anonymize_client_now(Client.objects.get(pk=person.pk), admin_user)
        return
    settings_obj = Settings.objects.get(facility=facility)
    count = anonymize_eligible_soft_deleted_clients(facility, settings_obj)
    if count != 1:
        raise AssertionError(f"the sweep anonymised {count} persons instead of one")


@pytest.mark.django_db(transaction=True)
class TestAnonymisationAgainstARegularAuditWriter:
    """The anonymisation with event history, owner path, against an audit
    writer of the same facility.

    ``writer_holds_chain_first`` is the cycle from the ticket: the writer
    holds the chain lock and has not inserted yet, the anonymisation opens
    the history and then waits for the chain lock for its own audit row.
    ``anonymisation_holds_history_first`` is the other order: the writer
    arrives while the history is open.
    """

    @pytest.mark.parametrize("entry", ["now", "sweep"])
    @pytest.mark.parametrize("order", ["writer_holds_chain_first", "anonymisation_holds_history_first"])
    def test_both_transactions_commit_and_the_chain_stays_intact(
        self, facility, admin_user, staff_user, doc_type_contact, monkeypatch, caplog, entry, order
    ):
        assert current_connection_owns("core_eventhistory"), (
            "precondition: only the table owner redacts the history in the transaction"
        )
        person = _trashed_person_with_history(facility, staff_user, doc_type_contact, admin_user)
        if entry == "sweep":
            _make_eligible_for_the_sweep(facility, person)
        event_ids = list(Event.objects.filter(client=person).values_list("pk", flat=True))
        assert EventHistory.objects.filter(event_id__in=event_ids).exists()

        pids: dict[str, int] = {}
        outcome: dict[str, str] = {}
        observed: dict[str, object] = {}
        writer_holds_chain = threading.Event()
        history_open = threading.Event()
        writer_finished = threading.Event()

        original_bypass = client_main.bypass_replication_triggers

        @contextmanager
        def observed_bypass(*args, **kwargs):
            with original_bypass(*args, **kwargs):
                if threading.current_thread().name == _ANONYMISATION:
                    observed["share_row_exclusive"] = _table_locks("ShareRowExclusiveLock")
                    history_open.set()
                    if order == "anonymisation_holds_history_first":
                        # Release once the writer is through or stuck on a lock.
                        observed["writer_met"] = _wait_until(
                            lambda: writer_finished.is_set() or _is_waiting_for_lock(pids.get(_WRITER, -1))
                        )
                        observed["writer_waited"] = not writer_finished.is_set()
                yield

        original_latest_link = chain_module._latest_link

        def observed_latest_link(facility_id):
            # Runs right after the chain lock and before the INSERT.
            if threading.current_thread().name == _WRITER and order == "writer_holds_chain_first":
                writer_holds_chain.set()
                if not history_open.wait(timeout=_WAIT_DEADLINE):
                    raise AssertionError("the anonymisation never opened the history")
                observed["anonymisation_met"] = _wait_until(lambda: _is_waiting_for_lock(pids.get(_ANONYMISATION, -1)))
            return original_latest_link(facility_id)

        monkeypatch.setattr(client_main, "bypass_replication_triggers", observed_bypass)
        monkeypatch.setattr(chain_module, "_latest_link", observed_latest_link)

        def anonymisation():
            try:
                pids[_ANONYMISATION] = _session_pid()
                if order == "writer_holds_chain_first" and not writer_holds_chain.wait(timeout=_WAIT_DEADLINE):
                    raise AssertionError("the writer never took the chain lock")
                _run_anonymisation(entry, facility, person, admin_user)
                outcome[_ANONYMISATION] = "anonymised"
            except Exception as exc:  # noqa: BLE001 - the outcome is asserted below
                outcome[_ANONYMISATION] = _describe(exc)
            finally:
                connections.close_all()

        def writer():
            try:
                if order == "anonymisation_holds_history_first" and not history_open.wait(timeout=_WAIT_DEADLINE):
                    raise AssertionError("the anonymisation never opened the history")
                with transaction.atomic():
                    pids[_WRITER] = _session_pid()
                    row = audit_event(AuditLog.Action.LOGIN, user=staff_user, facility=facility)
                observed["writer_row"] = row.pk
                outcome[_WRITER] = "written"
            except Exception as exc:  # noqa: BLE001 - the outcome is asserted below
                outcome[_WRITER] = _describe(exc)
            finally:
                writer_finished.set()
                connections.close_all()

        threads = [
            threading.Thread(target=anonymisation, name=_ANONYMISATION),
            threading.Thread(target=writer, name=_WRITER),
        ]
        with caplog.at_level(logging.INFO, logger=_CLIENT_LOGGER):
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=_JOIN_TIMEOUT)

        assert not any(thread.is_alive() for thread in threads), f"hung: {outcome}"
        assert outcome == {_ANONYMISATION: "anonymised", _WRITER: "written"}, outcome
        if order == "writer_holds_chain_first":
            assert observed["anonymisation_met"], "the anonymisation never waited for the chain lock"
        else:
            assert observed["writer_met"] and observed["writer_waited"] is False, observed
        # The redaction locks the history table only; the audit table stays
        # open for every writer.
        assert observed["share_row_exclusive"] == {"core_eventhistory"}, observed

        person.refresh_from_db()
        assert person.anonymized_at is not None
        assert (
            AuditLog.objects.filter(
                facility=facility, action=AuditLog.Action.CLIENT_ANONYMIZED, target_id=str(person.pk)
            ).count()
            == 1
        )
        assert [record.client_id for record in caplog.records if record.getMessage() == _ANONYMISED_LOG] == [
            str(person.pk)
        ]
        assert AuditLog.objects.filter(pk=observed["writer_row"]).exists()
        history = list(EventHistory.objects.filter(event_id__in=event_ids))
        assert history and all(row.data_after == client_main._REDACTED_HISTORY_MARKER for row in history)
        chain = verify_chain(facility)
        assert chain.ok, chain.breaks


@pytest.mark.django_db(transaction=True)
class TestAuditPruneAgainstAWriterWithHistory:
    """The prune holds the chain lock while it deletes. A writer of event
    documentation holds ``core_eventhistory`` and then waits for that chain
    lock; the prune must not need the history table in return."""

    def test_both_transactions_commit_and_the_chain_stays_intact(self, organization, monkeypatch):
        facility = Facility.objects.create(organization=organization, name="Prune lock order")
        old = timezone.now() - timedelta(days=1200)
        # Expired rows first: the chain keeps timestamps strictly increasing.
        for offset in range(3):
            AuditLog.objects.create(
                facility=facility, action=AuditLog.Action.LOGIN, timestamp=old + timedelta(seconds=offset)
            )
        settings_obj, _created = Settings.objects.get_or_create(facility=facility)
        settings_obj.auditlog_retention_months = 24
        settings_obj.save()
        staff = User.objects.create_user(
            username="prune-lock-order", password="x" * 40, facility=facility, role=User.Role.STAFF, is_staff=True
        )
        doc_type = DocumentType.objects.create(facility=facility, name="Kontakt")
        assert verify_chain(facility).ok

        pids: dict[str, int] = {}
        outcome: dict[str, object] = {}
        observed: dict[str, object] = {}
        writer_holds_history = threading.Event()
        prune_finished = threading.Event()
        opened: list[tuple] = []

        original_bypass = audit_pruning.bypass_replication_triggers

        @contextmanager
        def recording_bypass(tables=None):
            opened.append(tables)
            with original_bypass(tables=tables):
                yield

        original_lock_name = chain_module.advisory_lock_name

        def observed_lock_name(facility_id):
            # ``assign_chain_fields`` derives the name right before it takes the chain lock.
            if threading.current_thread().name == _WRITER and not writer_holds_history.is_set():
                observed["writer_history_lock"] = "core_eventhistory" in _table_locks("RowExclusiveLock")
                writer_holds_history.set()
                observed["prune_met"] = _wait_until(
                    lambda: prune_finished.is_set() or _is_waiting_for_lock(pids.get(_PRUNE, -1))
                )
                observed["prune_waited"] = not prune_finished.is_set()
            return original_lock_name(facility_id)

        monkeypatch.setattr(audit_pruning, "bypass_replication_triggers", recording_bypass)
        monkeypatch.setattr(chain_module, "advisory_lock_name", observed_lock_name)

        def writer():
            try:
                with transaction.atomic():
                    pids[_WRITER] = _session_pid()
                    event = create_event(
                        facility=facility,
                        user=staff,
                        document_type=doc_type,
                        occurred_at=timezone.now(),
                        data_json={"dauer": 5},
                    )
                observed["event"] = event.pk
                outcome[_WRITER] = "written"
            except Exception as exc:  # noqa: BLE001 - the outcome is asserted below
                outcome[_WRITER] = _describe(exc)
            finally:
                connections.close_all()

        def prune():
            try:
                pids[_PRUNE] = _session_pid()
                if not writer_holds_history.wait(timeout=_WAIT_DEADLINE):
                    raise AssertionError("the writer never reached its audit row")
                outcome[_PRUNE] = prune_auditlog(facility, settings_obj)
            except Exception as exc:  # noqa: BLE001 - the outcome is asserted below
                outcome[_PRUNE] = _describe(exc)
            finally:
                prune_finished.set()
                connections.close_all()

        threads = [threading.Thread(target=writer, name=_WRITER), threading.Thread(target=prune, name=_PRUNE)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=_JOIN_TIMEOUT)

        assert not any(thread.is_alive() for thread in threads), f"hung: {outcome}"
        assert outcome == {_WRITER: "written", _PRUNE: {"count": 3}}, outcome
        assert observed["writer_history_lock"] is True, observed
        assert observed["prune_met"] and observed["prune_waited"] is False, observed
        assert opened == [("core_auditlog",)], opened
        assert Event.objects.filter(pk=observed["event"]).exists()
        assert EventHistory.objects.filter(event_id=observed["event"]).exists()
        # A valid chain alone does not show that the writer's row exists.
        writer_rows = list(
            AuditLog.objects.filter(action=AuditLog.Action.EVENT_CREATE, target_id=str(observed["event"])).values_list(
                "facility_id", "target_type"
            )
        )
        assert writer_rows == [(facility.pk, "Event")], writer_rows
        assert AuditLog.objects.filter(facility=facility, action=AuditLog.Action.AUDIT_PRUNE_CHECKPOINT).count() == 1
        chain = verify_chain(facility)
        assert chain.ok, chain.breaks


@pytest.mark.django_db(transaction=True)
class TestAnonymisationDeadlockMessage:
    """A deadlock that remains anywhere in the anonymisation is answered with
    a message, not an error page. The cycle here is deliberately foreign: a
    second transaction locks an event of the person and then the person."""

    def test_the_trash_shows_a_retry_message_and_the_person_stays_unchanged(
        self, client, facility, admin_user, staff_user, doc_type_contact
    ):
        person = _trashed_person_with_history(facility, staff_user, doc_type_contact, admin_user)
        event = Event.objects.get(client=person)
        client.force_login(admin_user)
        with connection.cursor() as cur:
            cur.execute("SELECT pg_backend_pid()")
            request_pid = cur.fetchone()[0]
        outcome: dict[str, str] = {}
        holds_event = threading.Event()

        def other_transaction():
            try:
                with transaction.atomic():
                    with connection.cursor() as cur:
                        # The request is the side that detects the cycle.
                        cur.execute("SET LOCAL deadlock_timeout = '30s'")
                        cur.execute("SET LOCAL lock_timeout = %s", [_LOCK_TIMEOUT])
                    list(Event.objects.select_for_update().filter(pk=event.pk).values_list("pk", flat=True))
                    holds_event.set()
                    if not _wait_until(lambda: _is_waiting_for_lock(request_pid)):
                        raise AssertionError("the anonymisation never waited for the event")
                    list(Client.objects.select_for_update().filter(pk=person.pk).values_list("pk", flat=True))
                outcome["other"] = "committed"
            except Exception as exc:  # noqa: BLE001 - the outcome is asserted below
                outcome["other"] = _describe(exc)
            finally:
                connections.close_all()

        thread = threading.Thread(target=other_transaction)
        thread.start()
        try:
            assert holds_event.wait(timeout=_WAIT_DEADLINE)
            response = client.post(reverse("core:client_anonymize", args=[person.pk]))
        finally:
            thread.join(timeout=_JOIN_TIMEOUT)

        assert not thread.is_alive()
        assert outcome == {"other": "committed"}, outcome
        assert response.status_code == 302
        messages = [str(message.message) for message in response.wsgi_request._messages]
        assert any("gleichzeitigen Vorgang" in message for message in messages), messages
        person.refresh_from_db()
        assert person.anonymized_at is None
        assert person.pseudonym == "Lock-Order-Person"
        assert not AuditLog.objects.filter(action=AuditLog.Action.CLIENT_ANONYMIZED, target_id=str(person.pk)).exists()
        assert verify_chain(facility).ok

    @pytest.mark.parametrize("history", ["redacted", "deferred"])
    def test_a_deadlock_at_the_audit_row_rolls_back_the_whole_redaction(
        self, client, facility, admin_user, staff_user, doc_type_contact, monkeypatch, caplog, history
    ):
        """The late abort: the redaction is done, including the history, and
        the cycle closes at the chain lock of the ``CLIENT_ANONYMIZED`` row.
        Everything the redaction wrote rolls back with it. A connection that
        does not own the history table leaves the history to a later run
        instead; after the rollback it reports nothing as left over."""
        assert current_connection_owns("core_eventhistory"), (
            "precondition: only the table owner redacts the history in the transaction"
        )
        if history == "deferred":
            monkeypatch.setattr(client_main, "current_connection_owns", lambda table: False)
        person = _trashed_person_with_history(facility, staff_user, doc_type_contact, admin_user)
        event_ids = list(Event.objects.filter(client=person).values_list("pk", flat=True))

        def snapshot():
            return {
                "person": Client.objects.filter(pk=person.pk).values().get(),
                "events": list(Event.objects.filter(pk__in=event_ids).order_by("pk").values()),
                "history": list(EventHistory.objects.filter(event_id__in=event_ids).order_by("pk").values()),
            }

        before = snapshot()
        # Something the redaction would change: pseudonym, event fields, history.
        assert before["person"]["pseudonym"] == "Lock-Order-Person"
        assert before["events"] and all(row["data_json"] for row in before["events"])
        assert before["history"] and all(
            row["data_after"] != client_main._REDACTED_HISTORY_MARKER for row in before["history"]
        )
        assert not OfflineClientRevocation.objects.filter(client_pk=person.pk).exists()

        redaction: dict[str, bool] = {}
        original_redact_history = client_main._redact_event_history

        def recorded_redact_history(*args, **kwargs):
            original_redact_history(*args, **kwargs)
            redaction["history"] = True

        monkeypatch.setattr(client_main, "_redact_event_history", recorded_redact_history)
        client.force_login(admin_user)
        with connection.cursor() as cur:
            cur.execute("SELECT pg_backend_pid()")
            request_pid = cur.fetchone()[0]
        outcome: dict[str, object] = {}
        holds_chain = threading.Event()

        def other_transaction():
            try:
                with transaction.atomic():
                    with connection.cursor() as cur:
                        # The request is the side that detects the cycle.
                        cur.execute("SET LOCAL deadlock_timeout = '30s'")
                        cur.execute("SET LOCAL lock_timeout = %s", [_LOCK_TIMEOUT])
                        cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", [advisory_lock_name(facility.pk)])
                    holds_chain.set()
                    if not _wait_until(lambda: _is_waiting_for_advisory_lock(request_pid)):
                        raise AssertionError("the anonymisation never waited for the chain lock")
                    outcome["redacted_before_the_wait"] = redaction.get("history", False)
                    list(Client.objects.select_for_update().filter(pk=person.pk).values_list("pk", flat=True))
                outcome["other"] = "committed"
            except Exception as exc:  # noqa: BLE001 - the outcome is asserted below
                outcome["other"] = _describe(exc)
            finally:
                connections.close_all()

        thread = threading.Thread(target=other_transaction)
        thread.start()
        try:
            assert holds_chain.wait(timeout=_WAIT_DEADLINE)
            with caplog.at_level(logging.INFO, logger=_CLIENT_LOGGER):
                response = client.post(reverse("core:client_anonymize", args=[person.pk]))
        finally:
            thread.join(timeout=_JOIN_TIMEOUT)

        assert not thread.is_alive()
        assert outcome == {"redacted_before_the_wait": True, "other": "committed"}, outcome
        assert response.status_code == 302
        messages = [str(message.message) for message in response.wsgi_request._messages]
        assert any("gleichzeitigen Vorgang" in message for message in messages), messages
        assert snapshot() == before
        assert not OfflineClientRevocation.objects.filter(client_pk=person.pk).exists()
        assert not AuditLog.objects.filter(action=AuditLog.Action.CLIENT_ANONYMIZED, target_id=str(person.pk)).exists()
        # The operations log reports no anonymisation that rolled back, and
        # no history left to a later run for a person that is not anonymised.
        assert [record for record in caplog.records if record.getMessage() == _ANONYMISED_LOG] == []
        assert [record for record in caplog.records if record.getMessage().startswith(_DEFERRED_LOG)] == []
        assert verify_chain(facility).ok

    def test_the_history_left_to_a_later_run_is_reported_once_the_anonymisation_commits(
        self, client, facility, admin_user, staff_user, doc_type_contact, monkeypatch, caplog
    ):
        """The counterpart of the rollback: a committed anonymisation on a
        connection that does not own the history table reports its rows."""
        monkeypatch.setattr(client_main, "current_connection_owns", lambda table: False)
        person = _trashed_person_with_history(facility, staff_user, doc_type_contact, admin_user)
        rows = EventHistory.objects.filter(event__client=person).count()
        assert rows
        client.force_login(admin_user)

        with caplog.at_level(logging.INFO, logger=_CLIENT_LOGGER):
            response = client.post(reverse("core:client_anonymize", args=[person.pk]))

        assert response.status_code == 302
        person.refresh_from_db()
        assert person.anonymized_at is not None
        assert [record.getMessage() for record in caplog.records if record.getMessage().startswith(_DEFERRED_LOG)] == [
            f"{_DEFERRED_LOG} rows={rows} reason=connection_is_not_table_owner"
        ]
        assert [record.client_id for record in caplog.records if record.getMessage() == _ANONYMISED_LOG] == [
            str(person.pk)
        ]

    def test_another_database_error_is_not_turned_into_the_message(
        self, client, facility, admin_user, staff_user, doc_type_contact, monkeypatch
    ):
        from psycopg import errors

        person = _trashed_person_with_history(facility, staff_user, doc_type_contact, admin_user)

        def cancelled(*args, **kwargs):
            try:
                raise errors.QueryCanceled("canceling statement due to statement timeout")
            except errors.QueryCanceled as cause:
                raise OperationalError("canceling statement due to statement timeout") from cause

        monkeypatch.setattr("core.views.client_deletion.anonymize_client_now", cancelled)
        client.force_login(admin_user)

        with pytest.raises(OperationalError):
            client.post(reverse("core:client_anonymize", args=[person.pk]))
