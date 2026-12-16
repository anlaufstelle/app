"""The audit prune against writers that hold one lock and need a second one
(Refs #3258).

The prune takes, per facility: the protection gate, the settings row, the
person and record rows its expired entries name, the chain lock, and then
``SHARE ROW EXCLUSIVE`` on ``core_auditlog`` for the trigger bypass. A writer
that already holds a lock from this list and only then asks for an earlier
one closes a cycle, which PostgreSQL resolves with ``40P01``:

* the MFA bulk action wrote the audit row of the first facility (``ROW
  EXCLUSIVE`` on ``core_auditlog``) and only then asked for the chain lock of
  the second facility;
* the multi-row event import held the chain lock after its first row and
  only then locked the person of the next row;
* the admin bulk deletion wrote the audit row of the first object and only
  then asked for the chain lock of the next object's facility.

All three writers now take the earlier locks before the first audit row. The
import also resolves every row through the persons it locked: a person that
only got a pseudonym of the file after that lock is unknown to the run.

Without the prune, the rows a writer changes close cycles of the same kind:

* a quick template edit locks its row and then waits for the chain lock of
  its audit row, which the admin deletion held before it deleted that row;
  the deletion now locks its rows before the chain locks;
* an audit writer holds the chain lock and its foreign key check needs a key
  share lock on an account that the MFA bulk action locked for update before
  it waited for that chain lock; the action now locks the accounts without
  the key lock.

The tests run the real paths on separate PostgreSQL connections and meet at
the lock that closed the cycle. Pauses are bounded and released by
observation (``pg_locks``), never by a bare ``sleep``.
"""

import threading
import time
import uuid
from datetime import timedelta

import pytest
from django.contrib.messages.storage.fallback import FallbackStorage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection, connections, transaction
from django.urls import reverse
from django.utils import timezone

from core.admin.documents import QuickTemplateAdmin
from core.admin.users import UserAdmin, enforce_mfa_for_selected_users
from core.admin_site import anlaufstelle_admin_site
from core.models import (
    AuditLog,
    Client,
    DocumentType,
    Event,
    Facility,
    ImportJob,
    QuickTemplate,
    Settings,
    User,
)
from core.retention.audit_pruning import prune_auditlog
from core.services import import_engine
from core.services.audit import audit_event
from core.services.audit import chain as chain_module
from core.services.audit.chain import advisory_lock_id, verify_chain
from core.services.client import update_client

pytestmark = pytest.mark.postgres

# Long enough that ``deadlock_timeout`` (1 s) always decides first, short
# enough that a regression cannot hang the run.
_LOCK_TIMEOUT = "20s"
_JOIN_TIMEOUT = 60
_WAIT_DEADLINE = 30

_WRITER = "writer"
_PRUNE = "prune"
_DELETION = "deletion"
_MFA = "mfa"
_RENAME = "rename"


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


def _wait_until(predicate):
    deadline = time.monotonic() + _WAIT_DEADLINE
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


def _holds_audit_rows():
    """True once the current backend inserted into ``core_auditlog``."""
    return _holds_written_rows("core_auditlog")


def _holds_written_rows(table):
    """True once the current backend inserted, updated or deleted rows of *table*."""
    with connection.cursor() as cur:
        cur.execute(
            "SELECT EXISTS (SELECT 1 FROM pg_locks AS l JOIN pg_class AS c ON c.oid = l.relation "
            "WHERE l.pid = pg_backend_pid() AND l.granted AND l.mode = 'RowExclusiveLock' "
            "AND c.relname = %s)",
            [table],
        )
        return cur.fetchone()[0]


def _describe(exc):
    sqlstate = getattr(getattr(exc, "__cause__", None), "sqlstate", None)
    return "deadlock" if sqlstate == "40P01" else f"{type(exc).__name__}:{sqlstate}"


def _expired_rows(facility, count, *, target_ids=(), target_type="Client"):
    """Expired chain start of *facility*; *target_ids* name records of *target_type*."""
    old = timezone.now() - timedelta(days=1200)
    targets = list(target_ids)
    for offset in range(count):
        target = {"target_type": target_type, "target_id": str(targets[offset])} if offset < len(targets) else {}
        AuditLog.objects.create(
            facility=facility,
            action=AuditLog.Action.CLIENT_UPDATE if target else AuditLog.Action.LOGIN,
            timestamp=old + timedelta(seconds=offset),
            **target,
        )
    settings_obj, _created = Settings.objects.get_or_create(facility=facility)
    settings_obj.auditlog_retention_months = 24
    settings_obj.save()
    return settings_obj


def _run_pair(writer_target, prune_target, writer_ready, *, second=_PRUNE):
    """Run both sides; the *second* side starts once the writer reached its pause."""
    pids: dict[str, int] = {}
    outcome: dict[str, object] = {}

    def writer():
        try:
            pids[_WRITER] = _session_pid()
            outcome[_WRITER] = writer_target()
        except Exception as exc:  # noqa: BLE001 - the outcome is asserted by the caller
            outcome[_WRITER] = _describe(exc)
        finally:
            connections.close_all()

    def prune():
        try:
            pids[second] = _session_pid()
            if not writer_ready.wait(timeout=_WAIT_DEADLINE):
                raise AssertionError("the writer never reached its pause")
            outcome[second] = prune_target()
        except Exception as exc:  # noqa: BLE001 - the outcome is asserted by the caller
            outcome[second] = _describe(exc)
        finally:
            connections.close_all()

    threads = [threading.Thread(target=writer, name=_WRITER), threading.Thread(target=prune, name=second)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=_JOIN_TIMEOUT)
    assert not any(thread.is_alive() for thread in threads), f"hung: {outcome}"
    return pids, outcome


@pytest.mark.django_db(transaction=True)
class TestAuditPruneAgainstTheMfaBulkAction:
    """A super admin sets MFA for accounts of two facilities while the prune
    of the facility that comes second in the chain lock order runs."""

    def test_both_transactions_commit_and_both_chains_stay_intact(
        self, rf, organization, super_admin_user, monkeypatch
    ):
        facilities = [
            Facility.objects.create(organization=organization, name=f"MFA lock order {index}") for index in range(2)
        ]
        first, second = sorted(facilities, key=lambda facility: (advisory_lock_id(facility.pk), str(facility.pk)))
        settings_obj = _expired_rows(second, 3)
        accounts = [
            User.objects.create_user(
                username=f"mfa-lock-order-{index}",
                password="x" * 40,
                facility=facility,
                role=User.Role.STAFF,
                mfa_required=False,
            )
            for index, facility in enumerate((first, second))
        ]
        assert verify_chain(second).ok

        writer_ready = threading.Event()
        prune_finished = threading.Event()
        observed: dict[str, object] = {}
        pids: dict[str, int] = {}
        original_lock_name = chain_module.advisory_lock_name

        def observed_lock_name(facility_id):
            # The pause: the first audit row is written and the chain lock of
            # the second facility is next.
            if (
                threading.current_thread().name == _WRITER
                and facility_id == second.pk
                and not writer_ready.is_set()
                and _holds_audit_rows()
            ):
                writer_ready.set()
                observed["prune_met"] = _wait_until(
                    lambda: prune_finished.is_set() or _is_waiting_for_lock(pids.get(_PRUNE, -1))
                )
                observed["prune_waited"] = not prune_finished.is_set()
            return original_lock_name(facility_id)

        monkeypatch.setattr(chain_module, "advisory_lock_name", observed_lock_name)

        def bulk_action():
            request = rf.post("/admin/core/user/")
            request.user = super_admin_user
            request.current_facility = None
            request.session = {}
            request._messages = FallbackStorage(request)
            enforce_mfa_for_selected_users(
                UserAdmin(User, anlaufstelle_admin_site),
                request,
                User.objects.filter(pk__in=[account.pk for account in accounts]),
            )
            return "updated"

        def prune():
            pids[_PRUNE] = _session_pid()
            try:
                return prune_auditlog(second, settings_obj)
            finally:
                prune_finished.set()

        _pids, outcome = _run_pair(bulk_action, prune, writer_ready)

        assert outcome == {_WRITER: "updated", _PRUNE: {"count": 3}}, outcome
        assert observed["prune_met"] and observed["prune_waited"] is True, observed
        for account in accounts:
            account.refresh_from_db()
            assert account.mfa_required is True
            assert (
                AuditLog.objects.filter(
                    action=AuditLog.Action.USER_ACCESS_UPDATED,
                    facility=account.facility,
                    target_id=str(account.pk),
                ).count()
                == 1
            )
        assert AuditLog.objects.filter(facility=second, action=AuditLog.Action.AUDIT_PRUNE_CHECKPOINT).count() == 1
        for facility in (first, second):
            chain = verify_chain(facility)
            assert chain.ok, chain.breaks


@pytest.mark.django_db(transaction=True)
class TestAuditPruneAgainstAMultiRowEventImport:
    """An event import with two rows for two persons while the prune of the
    same facility locks the second person, named by an expired entry."""

    def test_both_transactions_commit_and_the_chain_stays_intact(self, organization, monkeypatch, settings, tmp_path):
        settings.MEDIA_ROOT = str(tmp_path)
        facility = Facility.objects.create(organization=organization, name="Import lock order")
        second_person_id = uuid.uuid4()
        # The expired entries come first: the chain keeps timestamps increasing.
        settings_obj = _expired_rows(facility, 3, target_ids=[second_person_id])
        importer = User.objects.create_user(
            username="import-lock-order",
            password="x" * 40,
            facility=facility,
            role=User.Role.FACILITY_ADMIN,
            is_staff=True,
        )
        doc_type = DocumentType.objects.create(facility=facility, name="Kontakt")
        persons = [
            Client.objects.create(
                facility=facility, pseudonym="Import-A", contact_stage=Client.ContactStage.IDENTIFIED
            ),
            Client.objects.create(
                pk=second_person_id,
                facility=facility,
                pseudonym="Import-B",
                contact_stage=Client.ContactStage.IDENTIFIED,
            ),
        ]
        job = import_engine.store_import_upload(
            facility,
            importer,
            SimpleUploadedFile(
                "import.csv",
                b"Datum;Person\n01.03.2026 09:30;Import-A\n01.03.2026 10:30;Import-B\n",
                content_type="text/csv",
            ),
            target_type=ImportJob.TargetType.EVENT,
            document_type=doc_type,
        )
        import_engine.apply_mapping(job, {"Datum": "occurred_at", "Person": "client_pseudonym"})
        assert verify_chain(facility).ok

        writer_ready = threading.Event()
        prune_finished = threading.Event()
        observed: dict[str, object] = {}
        pids: dict[str, int] = {}
        rows_started = []
        original_event_row = import_engine._import_event_row

        def observed_event_row(*args, **kwargs):
            rows_started.append(threading.current_thread().name)
            # The pause: the first row wrote its audit row (chain lock held),
            # the person of the second row is next.
            if threading.current_thread().name == _WRITER and len(rows_started) == 2:
                observed["writer_holds_audit_rows"] = _holds_audit_rows()
                writer_ready.set()
                observed["prune_met"] = _wait_until(
                    lambda: prune_finished.is_set() or _is_waiting_for_lock(pids.get(_PRUNE, -1))
                )
                observed["prune_waited"] = not prune_finished.is_set()
            return original_event_row(*args, **kwargs)

        monkeypatch.setattr(import_engine, "_import_event_row", observed_event_row)

        def run_import():
            result = import_engine.run_import(ImportJob.objects.get(pk=job.pk), importer, commit=True)
            return result["summary"]

        def prune():
            pids[_PRUNE] = _session_pid()
            try:
                return prune_auditlog(facility, settings_obj)
            finally:
                prune_finished.set()

        _pids, outcome = _run_pair(run_import, prune, writer_ready)

        assert outcome == {
            _WRITER: {"rows": 2, "created": 2, "errors": 0, "committed": True},
            _PRUNE: {"count": 3},
        }, outcome
        assert observed["writer_holds_audit_rows"] is True, observed
        assert observed["prune_met"] and observed["prune_waited"] is True, observed
        for person in persons:
            assert Event.objects.filter(client=person).count() == 1
        assert AuditLog.objects.filter(facility=facility, action=AuditLog.Action.EVENT_CREATE).count() == 2
        assert AuditLog.objects.filter(facility=facility, action=AuditLog.Action.AUDIT_PRUNE_CHECKPOINT).count() == 1
        chain = verify_chain(facility)
        assert chain.ok, chain.breaks


@pytest.mark.django_db(transaction=True)
class TestAuditPruneAgainstTheAdminBulkDeletion:
    """A super admin deletes quick templates of two facilities in one admin
    action while the prune of the facility that comes second in the chain
    lock order runs. Quick templates take no protection gate, so nothing
    else serializes the two transactions."""

    def test_both_transactions_commit_and_both_chains_stay_intact(
        self, rf, organization, super_admin_user, monkeypatch
    ):
        facilities = [
            Facility.objects.create(organization=organization, name=f"Bulk deletion lock order {index}")
            for index in range(2)
        ]
        first, second = sorted(facilities, key=lambda facility: (advisory_lock_id(facility.pk), str(facility.pk)))
        settings_obj = _expired_rows(second, 3)
        templates = [
            QuickTemplate.objects.create(
                facility=facility,
                document_type=DocumentType.objects.create(facility=facility, name="Kontakt"),
                name=f"Bulk deletion {index}",
            )
            for index, facility in enumerate((first, second))
        ]
        assert verify_chain(second).ok

        writer_ready = threading.Event()
        prune_finished = threading.Event()
        observed: dict[str, object] = {}
        pids: dict[str, int] = {}
        original_lock_name = chain_module.advisory_lock_name

        def observed_lock_name(facility_id):
            # The pause: the audit row of the first template is written and
            # the chain lock of the second facility is next.
            if (
                threading.current_thread().name == _WRITER
                and facility_id == second.pk
                and not writer_ready.is_set()
                and _holds_audit_rows()
            ):
                writer_ready.set()
                observed["prune_met"] = _wait_until(
                    lambda: prune_finished.is_set() or _is_waiting_for_lock(pids.get(_PRUNE, -1))
                )
                observed["prune_waited"] = not prune_finished.is_set()
            return original_lock_name(facility_id)

        monkeypatch.setattr(chain_module, "advisory_lock_name", observed_lock_name)

        def bulk_deletion():
            request = rf.post("/admin/core/quicktemplate/")
            request.user = super_admin_user
            request.current_facility = None
            QuickTemplateAdmin(QuickTemplate, anlaufstelle_admin_site).delete_queryset(
                request, QuickTemplate.objects.filter(pk__in=[template.pk for template in templates])
            )
            return "deleted"

        def prune():
            pids[_PRUNE] = _session_pid()
            try:
                return prune_auditlog(second, settings_obj)
            finally:
                prune_finished.set()

        _pids, outcome = _run_pair(bulk_deletion, prune, writer_ready)

        assert outcome == {_WRITER: "deleted", _PRUNE: {"count": 3}}, outcome
        assert observed["prune_met"] and observed["prune_waited"] is True, observed
        assert not QuickTemplate.objects.filter(pk__in=[template.pk for template in templates]).exists()
        for template in templates:
            assert list(
                AuditLog.objects.filter(action=AuditLog.Action.CONFIG_DELETE, target_id=str(template.pk)).values_list(
                    "facility_id", "target_type"
                )
            ) == [(template.facility_id, "QuickTemplate")]
        assert AuditLog.objects.filter(facility=second, action=AuditLog.Action.AUDIT_PRUNE_CHECKPOINT).count() == 1
        for facility in (first, second):
            chain = verify_chain(facility)
            assert chain.ok, chain.breaks


@pytest.mark.django_db(transaction=True)
class TestAuditPruneAgainstAnImportWithARenamedPerson:
    """A person gets the pseudonym of the second row only after the event
    import locked the persons its file names. The prune locks that person,
    named by an expired entry, and waits for the chain lock the first row
    holds."""

    def test_the_row_counts_as_an_unknown_person_and_both_transactions_end(
        self, organization, monkeypatch, settings, tmp_path
    ):
        settings.MEDIA_ROOT = str(tmp_path)
        facility = Facility.objects.create(organization=organization, name="Import rename lock order")
        renamed_id = uuid.uuid4()
        # The expired entries come first: the chain keeps timestamps increasing.
        settings_obj = _expired_rows(facility, 3, target_ids=[renamed_id])
        importer = User.objects.create_user(
            username="import-rename-lock-order",
            password="x" * 40,
            facility=facility,
            role=User.Role.FACILITY_ADMIN,
            is_staff=True,
        )
        doc_type = DocumentType.objects.create(facility=facility, name="Kontakt")
        named = Client.objects.create(
            facility=facility, pseudonym="Import-A", contact_stage=Client.ContactStage.IDENTIFIED
        )
        Client.objects.create(
            pk=renamed_id,
            facility=facility,
            pseudonym="Import-X",
            contact_stage=Client.ContactStage.IDENTIFIED,
        )
        job = import_engine.store_import_upload(
            facility,
            importer,
            SimpleUploadedFile(
                "import.csv",
                b"Datum;Person\n01.03.2026 09:30;Import-A\n01.03.2026 10:30;Import-B\n",
                content_type="text/csv",
            ),
            target_type=ImportJob.TargetType.EVENT,
            document_type=doc_type,
        )
        import_engine.apply_mapping(job, {"Datum": "occurred_at", "Person": "client_pseudonym"})
        assert verify_chain(facility).ok

        writer_ready = threading.Event()
        prune_finished = threading.Event()
        observed: dict[str, object] = {}
        pids: dict[str, int] = {}
        rows_started = []
        original_event_row = import_engine._import_event_row

        def rename():
            try:
                update_client(Client.objects.get(pk=renamed_id), importer, pseudonym="Import-B")
                observed["renamed"] = True
            except Exception as exc:  # noqa: BLE001 - the outcome is asserted below
                observed["renamed"] = _describe(exc)
            finally:
                connections.close_all()

        def observed_event_row(*args, **kwargs):
            if threading.current_thread().name == _WRITER:
                rows_started.append(len(rows_started) + 1)
                if len(rows_started) == 1:
                    # The persons of the file are locked and no audit row is
                    # written yet: another transaction gives a person the
                    # pseudonym of the second row and commits.
                    renaming = threading.Thread(target=rename, name=_RENAME)
                    renaming.start()
                    renaming.join(timeout=_JOIN_TIMEOUT)
                elif len(rows_started) == 2:
                    # The first row holds the chain lock; the second row is next.
                    observed["writer_holds_audit_rows"] = _holds_audit_rows()
                    writer_ready.set()
                    observed["prune_met"] = _wait_until(
                        lambda: prune_finished.is_set() or _is_waiting_for_lock(pids.get(_PRUNE, -1))
                    )
                    observed["prune_waited"] = not prune_finished.is_set()
            return original_event_row(*args, **kwargs)

        monkeypatch.setattr(import_engine, "_import_event_row", observed_event_row)

        def run_import():
            return import_engine.run_import(ImportJob.objects.get(pk=job.pk), importer, commit=True)

        def prune():
            pids[_PRUNE] = _session_pid()
            try:
                return prune_auditlog(facility, settings_obj)
            finally:
                prune_finished.set()

        _pids, outcome = _run_pair(run_import, prune, writer_ready)

        assert observed["renamed"] is True, observed
        assert Client.objects.get(pk=renamed_id).pseudonym == "Import-B"
        # The person renamed after the lock is unknown to this run, with the
        # message of every other unknown pseudonym; the run commits nothing.
        assert outcome == {
            _WRITER: {
                "summary": {"rows": 2, "created": 1, "errors": 1, "committed": False},
                "errors": [
                    {
                        "row": 3,
                        "column": "Person",
                        "code": "unknown_client",
                        "message": str(import_engine.ERROR_MESSAGES["unknown_client"]),
                    }
                ],
            },
            _PRUNE: {"count": 3},
        }, outcome
        # The stored job tells the same: validated with that error, not committed.
        job.refresh_from_db()
        assert job.status == ImportJob.Status.VALIDATED
        assert job.result_json == outcome[_WRITER]
        assert observed["writer_holds_audit_rows"] is True, observed
        assert observed["prune_met"] and observed["prune_waited"] is True, observed
        assert not Event.objects.filter(client__in=[named.pk, renamed_id]).exists()
        assert AuditLog.objects.filter(facility=facility, action=AuditLog.Action.EVENT_CREATE).count() == 0
        assert AuditLog.objects.filter(facility=facility, action=AuditLog.Action.AUDIT_PRUNE_CHECKPOINT).count() == 1
        chain = verify_chain(facility)
        assert chain.ok, chain.breaks


@pytest.mark.django_db(transaction=True)
class TestAdminDeletionAgainstAQuickTemplateEdit:
    """A facility admin saves a quick template while a super admin deletes it
    in the admin, alone or together with a template of another facility. The
    edit holds its protection gate and the template row and then waits for
    the chain lock of its audit row; the admin takes no gate for quick
    templates."""

    @pytest.mark.parametrize("deletion", ["bulk", "single"])
    def test_both_transactions_commit_and_both_chains_stay_intact(
        self, client, rf, facility, admin_user, super_admin_user, monkeypatch, deletion
    ):
        other = Facility.objects.create(organization=facility.organization, name="Deletion lock order")
        doc_type = DocumentType.objects.create(facility=facility, name="Kontakt")
        edited = QuickTemplate.objects.create(facility=facility, document_type=doc_type, name="Edited")
        templates = [edited]
        if deletion == "bulk":
            templates.append(
                QuickTemplate.objects.create(
                    facility=other,
                    document_type=DocumentType.objects.create(facility=other, name="Kontakt"),
                    name="Other facility",
                )
            )
        client.force_login(admin_user)
        for chain_facility in (facility, other):
            assert verify_chain(chain_facility).ok

        writer_ready = threading.Event()
        deletion_finished = threading.Event()
        observed: dict[str, object] = {}
        pids: dict[str, int] = {}
        original_lock_name = chain_module.advisory_lock_name

        def observed_lock_name(facility_id):
            # The pause: the edit saved the template row and asks for the
            # chain lock of its audit row next.
            if (
                threading.current_thread().name == _WRITER
                and facility_id == facility.pk
                and not writer_ready.is_set()
                and _holds_written_rows("core_quicktemplate")
            ):
                writer_ready.set()
                observed["deletion_met"] = _wait_until(
                    lambda: deletion_finished.is_set() or _is_waiting_for_lock(pids.get(_DELETION, -1))
                )
                observed["deletion_waited"] = not deletion_finished.is_set()
            return original_lock_name(facility_id)

        monkeypatch.setattr(chain_module, "advisory_lock_name", observed_lock_name)

        def edit():
            _session_pid()
            response = client.post(
                reverse("core:config_quick_template_update", args=[edited.pk]),
                {
                    "name": "Edited again",
                    "document_type": doc_type.pk,
                    "expected_type": doc_type.pk,
                    "sort_order": 0,
                    "is_active": "on",
                },
            )
            return "saved" if response.status_code == 302 else response.status_code

        def admin_deletion():
            pids[_DELETION] = _session_pid()
            try:
                request = rf.post("/admin/core/quicktemplate/")
                request.user = super_admin_user
                request.current_facility = None
                model_admin = QuickTemplateAdmin(QuickTemplate, anlaufstelle_admin_site)
                if deletion == "bulk":
                    model_admin.delete_queryset(
                        request, QuickTemplate.objects.filter(pk__in=[template.pk for template in templates])
                    )
                else:
                    model_admin.delete_model(request, QuickTemplate.objects.get(pk=edited.pk))
                return "deleted"
            finally:
                deletion_finished.set()

        _pids, outcome = _run_pair(edit, admin_deletion, writer_ready, second=_DELETION)

        assert outcome == {_WRITER: "saved", _DELETION: "deleted"}, outcome
        assert observed["deletion_met"] and observed["deletion_waited"] is True, observed
        assert not QuickTemplate.objects.filter(pk__in=[template.pk for template in templates]).exists()
        assert list(
            AuditLog.objects.filter(action=AuditLog.Action.CONFIG_UPDATE, target_id=str(edited.pk)).values_list(
                "facility_id", flat=True
            )
        ) == [facility.pk]
        for template in templates:
            assert list(
                AuditLog.objects.filter(action=AuditLog.Action.CONFIG_DELETE, target_id=str(template.pk)).values_list(
                    "facility_id", "target_type"
                )
            ) == [(template.facility_id, "QuickTemplate")]
        for chain_facility in (facility, other):
            chain = verify_chain(chain_facility)
            assert chain.ok, chain.breaks


@pytest.mark.django_db(transaction=True)
class TestMfaBulkActionAgainstAnAuditWriterOfTheAccount:
    """An account writes an audit row in its facility while a super admin
    sets MFA for it and an account of another facility. The writer holds the
    chain lock; its foreign key check needs a key share lock on the account
    row the bulk action locked before it waited for that chain lock."""

    def test_both_transactions_commit_and_both_chains_stay_intact(
        self, rf, organization, super_admin_user, monkeypatch
    ):
        facilities = [
            Facility.objects.create(organization=organization, name=f"MFA key lock {index}") for index in range(2)
        ]
        first, second = sorted(facilities, key=lambda facility: (advisory_lock_id(facility.pk), str(facility.pk)))
        accounts = [
            User.objects.create_user(
                username=f"mfa-key-lock-{index}",
                password="x" * 40,
                facility=facility,
                role=User.Role.STAFF,
                mfa_required=False,
            )
            for index, facility in enumerate((first, second))
        ]

        writer_ready = threading.Event()
        action_finished = threading.Event()
        observed: dict[str, object] = {}
        pids: dict[str, int] = {}
        original_latest_link = chain_module._latest_link

        def observed_latest_link(facility_id):
            # Runs right after the chain lock and before the INSERT.
            if threading.current_thread().name == _WRITER and not writer_ready.is_set():
                writer_ready.set()
                observed["action_met"] = _wait_until(
                    lambda: action_finished.is_set() or _is_waiting_for_lock(pids.get(_MFA, -1))
                )
                observed["action_waited"] = not action_finished.is_set()
            return original_latest_link(facility_id)

        monkeypatch.setattr(chain_module, "_latest_link", observed_latest_link)

        def write():
            with transaction.atomic():
                row = audit_event(AuditLog.Action.LOGIN, user=accounts[0], facility=first)
            observed["writer_row"] = row.pk
            return "written"

        def bulk_action():
            pids[_MFA] = _session_pid()
            try:
                request = rf.post("/admin/core/user/")
                request.user = super_admin_user
                request.current_facility = None
                request.session = {}
                request._messages = FallbackStorage(request)
                enforce_mfa_for_selected_users(
                    UserAdmin(User, anlaufstelle_admin_site),
                    request,
                    User.objects.filter(pk__in=[account.pk for account in accounts]),
                )
                return "updated"
            finally:
                action_finished.set()

        _pids, outcome = _run_pair(write, bulk_action, writer_ready, second=_MFA)

        assert outcome == {_WRITER: "written", _MFA: "updated"}, outcome
        assert observed["action_met"] and observed["action_waited"] is True, observed
        assert AuditLog.objects.filter(
            pk=observed["writer_row"], action=AuditLog.Action.LOGIN, user=accounts[0]
        ).exists()
        for account in accounts:
            account.refresh_from_db()
            assert account.mfa_required is True
            assert (
                AuditLog.objects.filter(
                    action=AuditLog.Action.USER_ACCESS_UPDATED,
                    facility=account.facility,
                    target_id=str(account.pk),
                ).count()
                == 1
            )
        for facility in (first, second):
            chain = verify_chain(facility)
            assert chain.ok, chain.breaks
