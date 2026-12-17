"""The lock order of the admin deletion and what it deletes under it
(Refs #3258).

The single and the bulk deletion of ``AdminWriteAuditMixin`` take their
locks in one order, shared with the audit prune, the event import, the
anonymisation and the MFA bulk action. An admin that overrides them may lock
more before: the bulk deletion of document types and field templates takes
the gates and its rows with the stronger key lock first. The tests check
account and quick template deletions:

1. the protection gates of the facilities whose configuration it removes;
2. the records whose reference to the rows to delete the deletion clears
   (persons, cases, events, episodes, work items), by model in that order
   and by primary key within a model;
3. the rows to delete, in primary-key order, without the key lock;
4. every chain lock, by lock key;
5. the audit rows and the deletion itself.

What the lock in step 3 returns decides what is deleted:

* the rows read first bound a bulk deletion; a row that matches the
  selection only since then stays;
* a row that another deletion removed while this one waited is neither
  deleted nor audited a second time; the delete view answers as for an
  object that does not exist;
* a row the admin may no longer delete stays, in a bulk deletion as in a
  single one; an account promoted to super admin is out of a facility
  admin's reach and is treated as gone;
* an account whose ``created_by`` reference the audit prune locks through an
  expired entry is deleted without a deadlock, since step 2 precedes step 4.

The tests run the real paths on separate PostgreSQL connections. Pauses are
bounded and released by observation (``pg_locks``), never by a bare
``sleep``.
"""

import html
import re
import threading
import uuid

import pytest
from django.contrib import messages as message_levels
from django.contrib.admin.helpers import ACTION_CHECKBOX_NAME
from django.contrib.admin.models import LogEntry
from django.contrib.messages.storage.cookie import CookieStorage
from django.db import connection, connections
from django.db.models import Q
from django.test import Client as HttpClient
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import translation

from core.admin import mixins as admin_mixins
from core.admin.documents import QuickTemplateAdmin
from core.admin.users import UserAdmin
from core.admin_site import anlaufstelle_admin_site
from core.models import AuditLog, Client, DocumentType, Facility, QuickTemplate, User, WorkItem
from core.retention.audit_pruning import prune_auditlog
from core.services.audit import chain as chain_module
from core.services.audit.chain import verify_chain
from tests.test_audit_prune_lock_order_writers import (
    _DELETION,
    _JOIN_TIMEOUT,
    _PRUNE,
    _WRITER,
    _describe,
    _expired_rows,
    _holds_written_rows,
    _is_waiting_for_lock,
    _run_pair,
    _session_pid,
    _wait_until,
)

pytestmark = pytest.mark.postgres

_CONFIG_DELETE = AuditLog.Action.CONFIG_DELETE


def _admin_request(rf, user, facility=None):
    request = rf.post("/admin/")
    request.user = user
    request.current_facility = facility
    return request


def _confirmation_request(rf, user, facility, pks):
    """The confirming POST of the delete action for *pks*.

    The confirmation page listed the accounts of *pks* the admin reached at
    that moment and signed that listing into its form; only that listing
    counts for the warning (Refs #3258).
    """
    page = rf.post("/admin/", {"action": "delete_selected", ACTION_CHECKBOX_NAME: [str(pk) for pk in pks]})
    page.user = user
    page.current_facility = facility
    model_admin = UserAdmin(User, anlaufstelle_admin_site)
    listed = model_admin.get_queryset(page).filter(pk__in=pks).values_list("pk", flat=True)
    request = rf.post(
        "/admin/",
        {
            "action": "delete_selected",
            "post": "yes",
            ACTION_CHECKBOX_NAME: [str(pk) for pk in pks],
            _PROOF_FIELD: model_admin._selection_proof(page, listed),
        },
    )
    request.user = user
    request.current_facility = facility
    return request


def _deletion_rows(target):
    return list(
        AuditLog.objects.filter(action=_CONFIG_DELETE, target_id=str(target)).values_list("facility_id", "target_type")
    )


def _template_form(template, *, active):
    data = {
        "name": template.name,
        "document_type": template.document_type_id,
        "expected_type": template.document_type_id,
        "sort_order": 0,
    }
    if active:
        data["is_active"] = "on"
    return data


@pytest.mark.django_db(transaction=True)
class TestAdminBulkDeletionIsBoundToTheRowsItReadFirst:
    """A super admin deletes every active quick template of a facility. After
    the admin read that selection and before it locks the rows, a facility
    admin saves another template and commits."""

    @pytest.mark.parametrize("change", ["joins", "leaves"])
    def test_a_row_that_changed_sides_since_the_first_read_is_not_deleted(
        self, client, rf, facility, admin_user, super_admin_user, monkeypatch, change
    ):
        doc_type = DocumentType.objects.create(facility=facility, name="Kontakt")
        selected = QuickTemplate.objects.create(facility=facility, document_type=doc_type, name="Selected")
        changed = QuickTemplate.objects.create(
            facility=facility, document_type=doc_type, name="Changed", is_active=change == "leaves"
        )
        client.force_login(admin_user)
        assert verify_chain(facility).ok

        observed: dict[str, object] = {}
        original_facility_ids = admin_mixins._configuration_facility_ids

        def edit():
            try:
                response = client.post(
                    reverse("core:config_quick_template_update", args=[changed.pk]),
                    _template_form(changed, active=change == "joins"),
                )
                observed["edit"] = "saved" if response.status_code == 302 else response.status_code
            except Exception as exc:  # noqa: BLE001 - the outcome is asserted below
                observed["edit"] = _describe(exc)
            finally:
                connections.close_all()

        def observed_facility_ids(objects):
            # Runs right after the first read of the selection and before its
            # row locks: the other transaction saves the template and commits.
            if threading.current_thread().name == _DELETION and "read_first" not in observed:
                observed["read_first"] = {obj.pk for obj in objects}
                editing = threading.Thread(target=edit, name=_WRITER)
                editing.start()
                editing.join(timeout=_JOIN_TIMEOUT)
            return original_facility_ids(objects)

        monkeypatch.setattr(admin_mixins, "_configuration_facility_ids", observed_facility_ids)

        outcome: dict[str, object] = {}

        def admin_deletion():
            try:
                _session_pid()
                QuickTemplateAdmin(QuickTemplate, anlaufstelle_admin_site).delete_queryset(
                    _admin_request(rf, super_admin_user),
                    QuickTemplate.objects.filter(facility=facility, is_active=True),
                )
                outcome[_DELETION] = "deleted"
            except Exception as exc:  # noqa: BLE001 - the outcome is asserted below
                outcome[_DELETION] = _describe(exc)
            finally:
                connections.close_all()

        deleting = threading.Thread(target=admin_deletion, name=_DELETION)
        deleting.start()
        deleting.join(timeout=_JOIN_TIMEOUT)

        assert not deleting.is_alive()
        assert outcome == {_DELETION: "deleted"}, outcome
        assert observed["edit"] == "saved", observed
        assert observed["read_first"] == ({selected.pk} if change == "joins" else {selected.pk, changed.pk})
        assert not QuickTemplate.objects.filter(pk=selected.pk).exists()
        assert _deletion_rows(selected.pk) == [(facility.pk, "QuickTemplate")]
        # The other template was saved, not deleted: it joined the selection
        # after the first read, or left it before the lock.
        assert QuickTemplate.objects.get(pk=changed.pk).is_active is (change == "joins")
        assert _deletion_rows(changed.pk) == []
        assert AuditLog.objects.filter(action=AuditLog.Action.CONFIG_UPDATE, target_id=str(changed.pk)).count() == 1
        chain = verify_chain(facility)
        assert chain.ok, chain.breaks


@pytest.mark.django_db(transaction=True)
class TestTwoDeletionsOfOneQuickTemplate:
    """A facility admin deletes a quick template in the configuration while a
    super admin confirms the deletion of the same template in the admin. The
    configuration view holds the row; the admin waits for it and finds
    nothing left."""

    def test_the_deletion_is_recorded_once_and_the_admin_reports_a_missing_object(
        self, client, facility, admin_user, super_admin_user, monkeypatch
    ):
        doc_type = DocumentType.objects.create(facility=facility, name="Kontakt")
        template = QuickTemplate.objects.create(facility=facility, document_type=doc_type, name="Deleted twice")
        client.force_login(admin_user)
        admin_client = HttpClient()
        admin_client.force_login(super_admin_user)
        # What the admin answers for an object that does not exist; asked on
        # a session of its own, so that its message does not carry over.
        missing = uuid.uuid4()
        control_client = HttpClient()
        control_client.force_login(super_admin_user)
        control = control_client.post(reverse("admin:core_quicktemplate_delete", args=[missing]), {"post": "yes"})
        expected_messages = [
            (message.level, str(message.message).replace(str(missing), str(template.pk)))
            for message in control.wsgi_request._messages
        ]
        assert control.status_code == 302 and control["Location"] == reverse("admin:index")
        assert [level for level, _text in expected_messages] == [message_levels.WARNING]
        assert verify_chain(facility).ok

        writer_ready = threading.Event()
        deletion_finished = threading.Event()
        observed: dict[str, object] = {}
        pids: dict[str, int] = {}
        original_lock_name = chain_module.advisory_lock_name

        def observed_lock_name(facility_id):
            # The pause: the configuration view deleted the row and asks for
            # the chain lock of its audit row next.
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

        def configuration_deletion():
            _session_pid()
            response = client.post(reverse("core:config_quick_template_delete", args=[template.pk]))
            return "deleted" if response.status_code == 302 else response.status_code

        def admin_deletion():
            pids[_DELETION] = _session_pid()
            try:
                response = admin_client.post(
                    reverse("admin:core_quicktemplate_delete", args=[template.pk]), {"post": "yes"}
                )
                return {
                    "status": response.status_code,
                    "location": response.get("Location"),
                    "messages": [(message.level, str(message.message)) for message in response.wsgi_request._messages],
                }
            finally:
                deletion_finished.set()

        _pids, outcome = _run_pair(configuration_deletion, admin_deletion, writer_ready, second=_DELETION)

        assert outcome == {
            _WRITER: "deleted",
            _DELETION: {"status": 302, "location": reverse("admin:index"), "messages": expected_messages},
        }, outcome
        assert observed["deletion_met"] and observed["deletion_waited"] is True, observed
        assert not QuickTemplate.objects.filter(pk=template.pk).exists()
        assert _deletion_rows(template.pk) == [(facility.pk, "QuickTemplate")]
        # The admin's own log entry rolled back with the deletion it did not make.
        assert not LogEntry.objects.filter(object_id=str(template.pk)).exists()
        chain = verify_chain(facility)
        assert chain.ok, chain.breaks


@pytest.mark.django_db
class TestAdminDeletionReadsItsTargetAgain:
    """The single deletion decides on the row it locked, not on the object
    the confirmation page read."""

    def test_an_account_that_left_the_admins_facility_is_not_deleted(self, rf, facility, admin_user, staff_user):
        stale = User.objects.get(pk=staff_user.pk)
        other = Facility.objects.create(organization=facility.organization, name="Out of reach")
        User.objects.filter(pk=staff_user.pk).update(facility=other)

        with pytest.raises(admin_mixins.DeletionTargetGoneError):
            UserAdmin(User, anlaufstelle_admin_site).delete_model(_admin_request(rf, admin_user, facility), stale)

        assert User.objects.filter(pk=staff_user.pk).exists()
        assert _deletion_rows(staff_user.pk) == []

    def test_an_account_promoted_out_of_the_admins_reach_is_not_deleted(self, rf, facility, admin_user, staff_user):
        """A facility admin no longer sees an account promoted to super admin
        since the confirmation page: the deletion treats it as gone, as for
        an object that does not exist, and neither deletes nor audits it."""
        stale = User.objects.get(pk=staff_user.pk)
        User.objects.filter(pk=staff_user.pk).update(role=User.Role.SUPER_ADMIN)

        with pytest.raises(admin_mixins.DeletionTargetGoneError):
            UserAdmin(User, anlaufstelle_admin_site).delete_model(_admin_request(rf, admin_user, facility), stale)

        assert User.objects.filter(pk=staff_user.pk).exists()
        assert _deletion_rows(staff_user.pk) == []


@pytest.mark.django_db(transaction=True)
class TestAdminBulkDeletionChecksThePermissionOnTheLockedRow:
    """A facility admin deletes two accounts of the facility. After the
    deletion read the selection and before it locks the rows, a super admin
    promotes one of them to super admin and commits. The selection here is a
    plain queryset of the model, which keeps the promoted row: it stands for
    a change of the permission that leaves the row in the selection."""

    def test_a_bulk_deletion_keeps_an_account_the_admin_may_no_longer_delete(
        self, rf, facility, admin_user, staff_user, monkeypatch
    ):
        other = User.objects.create_user(
            username="bulk-deletion-other", password="x" * 40, facility=facility, role=User.Role.STAFF
        )
        assert verify_chain(facility).ok

        observed: dict[str, object] = {}
        original_facility_ids = admin_mixins._configuration_facility_ids

        def promote():
            try:
                User.objects.filter(pk=staff_user.pk).update(role=User.Role.SUPER_ADMIN)
                observed["promotion"] = "committed"
            except Exception as exc:  # noqa: BLE001 - the outcome is asserted below
                observed["promotion"] = _describe(exc)
            finally:
                connections.close_all()

        def observed_facility_ids(objects):
            # Runs right after the first read of the selection and before its
            # row locks: the other connection promotes the account and commits.
            if threading.current_thread().name == _DELETION and "read_first" not in observed:
                observed["read_first"] = {obj.pk: obj.role for obj in objects}
                promoting = threading.Thread(target=promote, name=_WRITER)
                promoting.start()
                promoting.join(timeout=_JOIN_TIMEOUT)
            return original_facility_ids(objects)

        monkeypatch.setattr(admin_mixins, "_configuration_facility_ids", observed_facility_ids)

        outcome: dict[str, object] = {}

        def admin_deletion():
            try:
                _session_pid()
                request = _admin_request(rf, admin_user, facility)
                request._messages = CookieStorage(request)
                with translation.override("de"):
                    UserAdmin(User, anlaufstelle_admin_site).delete_queryset(
                        request, User.objects.filter(pk__in=[staff_user.pk, other.pk])
                    )
                    outcome["notices"] = [(message.level, str(message.message)) for message in request._messages]
                outcome[_DELETION] = "deleted"
            except Exception as exc:  # noqa: BLE001 - the outcome is asserted below
                outcome[_DELETION] = _describe(exc)
            finally:
                connections.close_all()

        deleting = threading.Thread(target=admin_deletion, name=_DELETION)
        deleting.start()
        deleting.join(timeout=_JOIN_TIMEOUT)

        assert not deleting.is_alive()
        assert outcome[_DELETION] == "deleted", outcome
        assert observed["promotion"] == "committed", observed
        # The first read still saw two staff accounts: the promotion came
        # after it, and only the read under the row lock can see it.
        assert observed["read_first"] == {staff_user.pk: User.Role.STAFF, other.pk: User.Role.STAFF}
        assert User.objects.get(pk=staff_user.pk).role == User.Role.SUPER_ADMIN
        assert _deletion_rows(staff_user.pk) == []
        assert not User.objects.filter(pk=other.pk).exists()
        assert _deletion_rows(other.pk) == [(facility.pk, "User")]
        assert outcome["notices"] == [
            (message_levels.WARNING, "1 Benutzer nicht gelöscht: Die Berechtigung zum Löschen fehlt."),
        ]
        chain = verify_chain(facility)
        assert chain.ok, chain.breaks


@pytest.mark.django_db(transaction=True)
class TestAdminBulkDeletionOfTheChangelistSelection:
    """The changelist hands the delete action a selection built from the
    user admin's queryset. A facility admin no longer sees an account that a
    super admin promoted to super admin, so the deletion keeps it, whether
    the promotion committed before the selection was read or while the
    deletion waited for its row locks.

    Changed requirement (Refs #3258): a chosen account that still exists
    and has left the admin's reach counts as skipped, with the warning of
    the other skipped targets and without its name. Before, the deletion
    dropped it without a word. Chosen are the accounts the confirmation page
    listed; the server notes that listing, so the request is built after it."""

    @pytest.mark.parametrize("promoted", ["before the selection", "before the row locks"])
    def test_a_promoted_account_is_skipped_with_a_warning(
        self, rf, facility, admin_user, staff_user, monkeypatch, promoted
    ):
        other = User.objects.create_user(
            username="bulk-deletion-other", password="x" * 40, facility=facility, role=User.Role.STAFF
        )
        assert verify_chain(facility).ok

        observed: dict[str, object] = {}
        original_facility_ids = admin_mixins._configuration_facility_ids

        def promote():
            try:
                User.objects.filter(pk=staff_user.pk).update(role=User.Role.SUPER_ADMIN)
                observed["promotion"] = "committed"
            except Exception as exc:  # noqa: BLE001 - the outcome is asserted below
                observed["promotion"] = _describe(exc)
            finally:
                connections.close_all()

        def observed_facility_ids(objects):
            # Runs right after the first read of the selection and before its
            # row locks.
            if threading.current_thread().name == _DELETION and "read_first" not in observed:
                observed["read_first"] = {obj.pk: obj.role for obj in objects}
                if promoted == "before the row locks":
                    promoting = threading.Thread(target=promote, name=_WRITER)
                    promoting.start()
                    promoting.join(timeout=_JOIN_TIMEOUT)
            return original_facility_ids(objects)

        monkeypatch.setattr(admin_mixins, "_configuration_facility_ids", observed_facility_ids)
        # The confirmation page lists both accounts; its confirmation posts them.
        request = _confirmation_request(rf, admin_user, facility, [staff_user.pk, other.pk])
        if promoted == "before the selection":
            promote()

        outcome: dict[str, object] = {}

        def admin_deletion():
            try:
                _session_pid()
                request._messages = CookieStorage(request)
                model_admin = UserAdmin(User, anlaufstelle_admin_site)
                with translation.override("de"):
                    model_admin.delete_queryset(
                        request, model_admin.get_queryset(request).filter(pk__in=[staff_user.pk, other.pk])
                    )
                    outcome["notices"] = [(message.level, str(message.message)) for message in request._messages]
                outcome[_DELETION] = "deleted"
            except Exception as exc:  # noqa: BLE001 - the outcome is asserted below
                outcome[_DELETION] = _describe(exc)
            finally:
                connections.close_all()

        deleting = threading.Thread(target=admin_deletion, name=_DELETION)
        deleting.start()
        deleting.join(timeout=_JOIN_TIMEOUT)

        assert not deleting.is_alive()
        assert outcome[_DELETION] == "deleted", outcome
        assert observed["promotion"] == "committed", observed
        if promoted == "before the selection":
            assert observed["read_first"] == {other.pk: User.Role.STAFF}
        else:
            assert observed["read_first"] == {staff_user.pk: User.Role.STAFF, other.pk: User.Role.STAFF}
        assert User.objects.get(pk=staff_user.pk).role == User.Role.SUPER_ADMIN
        assert _deletion_rows(staff_user.pk) == []
        # The promoted account is skipped like a denied deletion; the warning
        # does not name it.
        assert outcome["notices"] == [
            (message_levels.WARNING, "1 Benutzer nicht gelöscht: Die Berechtigung zum Löschen fehlt."),
        ]
        assert not User.objects.filter(pk=other.pk).exists()
        assert _deletion_rows(other.pk) == [(facility.pk, "User")]
        chain = verify_chain(facility)
        assert chain.ok, chain.breaks


@pytest.mark.django_db
class TestAdminBulkDeletionWarnsOnlyAboutAccountsInReach:
    """Refs #3258: the warning counts chosen accounts of the admin's own
    facility only. An account of another facility in the posted selection
    was never in reach; counting it would tell whether it exists."""

    def test_a_posted_account_of_another_facility_is_neither_deleted_nor_counted(
        self, rf, facility, admin_user, staff_user, second_facility_user
    ):
        request = _confirmation_request(rf, admin_user, facility, [staff_user.pk, second_facility_user.pk])
        request._messages = CookieStorage(request)
        model_admin = UserAdmin(User, anlaufstelle_admin_site)
        with translation.override("de"):
            model_admin.delete_queryset(
                request, model_admin.get_queryset(request).filter(pk__in=[staff_user.pk, second_facility_user.pk])
            )
            notices = [(message.level, str(message.message)) for message in request._messages]

        assert notices == []
        assert not User.objects.filter(pk=staff_user.pk).exists()
        assert User.objects.filter(pk=second_facility_user.pk).exists()
        assert _deletion_rows(second_facility_user.pk) == []


_USER_CHANGELIST = "/admin-mgmt/core/user/"
_SKIPPED = (message_levels.WARNING, "1 Benutzer nicht gelöscht: Die Berechtigung zum Löschen fehlt.")
_DELETED = (message_levels.SUCCESS, "Erfolgreich 1 Benutzer gelöscht.")


_ASK_AGAIN = (
    message_levels.WARNING,
    "Die Auswahl ließ sich nicht bestätigen. Bitte bestätigen Sie die Löschung erneut.",
)


# The form field of the confirmation page that carries the signed listing.
_PROOF_FIELD = "_confirmed_selection"


def _proof(page):
    """The signed listing in the form of a confirmation page, as a browser posts it back; ``None`` without one."""
    found = re.search(rf'<input type="hidden" name="{_PROOF_FIELD}" value="([^"]+)">', page.content.decode())
    return html.unescape(found.group(1)) if found else None


def _delete_action(client, pks, *, confirm=None):
    """Post the delete action; *confirm* is the confirmation page whose form confirms it, or a proof string."""
    data = {"action": "delete_selected", ACTION_CHECKBOX_NAME: [str(pk) for pk in pks]}
    if confirm is not None:
        data["post"] = "yes"
        proof = confirm if isinstance(confirm, str) else _proof(confirm)
        if proof is not None:
            data[_PROOF_FIELD] = proof
    return client.post(_USER_CHANGELIST, data, HTTP_ACCEPT_LANGUAGE="de")


def _notices(response):
    from django.contrib.messages import get_messages

    return [(message.level, str(message.message)) for message in get_messages(response.wsgi_request)]


def _logged_deletions(pk):
    from django.contrib.admin.models import DELETION

    return list(LogEntry.objects.filter(action_flag=DELETION, object_id=str(pk)).values_list("user_id", flat=True))


@pytest.mark.django_db
@pytest.mark.parametrize("bulk", [True, False], ids=["bulk", "single"])
def test_protected_field_template_deletion_reports_only_the_error(
    client, admin_user, field_template, client_identified, bulk
):
    client_identified.data_json = {field_template.slug: "In use"}
    client_identified.save(update_fields=["data_json"])
    client.force_login(admin_user)
    if bulk:
        path = reverse("admin:core_fieldtemplate_changelist")
        data = {"action": "delete_selected", ACTION_CHECKBOX_NAME: [str(field_template.pk)]}
        page = client.post(path, data)
        assert page.status_code == 200
        proof = _proof(page)
        assert proof
        data[_PROOF_FIELD] = proof
    else:
        path = reverse("admin:core_fieldtemplate_delete", args=[field_template.pk])
        data = {}
    response = client.post(path, {**data, "post": "yes"})

    assert response.status_code == 302
    field_template.refresh_from_db()
    notices = _notices(response)
    assert [level for level, _ in notices] == [message_levels.ERROR]
    assert field_template.slug in notices[0][1]
    assert _logged_deletions(field_template.pk) == []
    assert _deletion_rows(field_template.pk) == []


@pytest.mark.django_db
class TestAdminBulkDeletionConfirmedOverHttp:
    """Refs #3258: the delete action through the user admin's URL.

    The confirmation page lists the chosen accounts; a super admin promotes
    one of them, with or without removing its facility, before the facility
    admin confirms. The account stays and counts in the anonymous warning,
    also when it was the only one chosen and Django's action finds nothing
    left to delete. Only accounts the confirmation page listed count: an id
    added to the confirming POST does not tell whether a hidden account
    exists."""

    @pytest.mark.parametrize(
        "change",
        [{"role": User.Role.SUPER_ADMIN}, {"role": User.Role.SUPER_ADMIN, "facility": None}],
        ids=["promoted", "promoted-without-facility"],
    )
    @pytest.mark.parametrize("chosen", ["only-the-promoted", "with-another"])
    def test_a_promoted_account_is_skipped_with_a_warning(
        self, client, facility, admin_user, staff_user, change, chosen
    ):
        other = User.objects.create_user(
            username="http-deletion-other", password="x" * 40, facility=facility, role=User.Role.STAFF
        )
        pks = [staff_user.pk] + ([other.pk] if chosen == "with-another" else [])
        client.force_login(admin_user)
        page = _delete_action(client, pks)
        assert page.status_code == 200
        assert {obj.pk for obj in page.context["queryset"]} == set(pks)
        User.objects.filter(pk=staff_user.pk).update(**change)

        response = _delete_action(client, pks, confirm=page)

        assert response.status_code == 302
        assert response["Location"] == _USER_CHANGELIST
        if chosen == "with-another":
            assert _notices(response) == [_SKIPPED, _DELETED]
            assert not User.objects.filter(pk=other.pk).exists()
            assert _logged_deletions(other.pk) == [admin_user.pk]
            assert _deletion_rows(other.pk) == [(facility.pk, "User")]
        else:
            assert _notices(response) == [_SKIPPED]
            assert User.objects.filter(pk=other.pk).exists()
        assert User.objects.get(pk=staff_user.pk).role == User.Role.SUPER_ADMIN
        assert _logged_deletions(staff_user.pk) == []
        assert _deletion_rows(staff_user.pk) == []

    def test_an_account_the_confirmation_page_did_not_list_is_not_counted(
        self, client, facility, admin_user, staff_user
    ):
        hidden = User.objects.create_user(
            username="http-deletion-hidden", password="x" * 40, facility=facility, role=User.Role.SUPER_ADMIN
        )
        client.force_login(admin_user)
        page = _delete_action(client, [staff_user.pk])
        assert page.status_code == 200

        response = _delete_action(client, [staff_user.pk, hidden.pk], confirm=page)

        assert response.status_code == 302
        assert _notices(response) == [_DELETED]
        assert not User.objects.filter(pk=staff_user.pk).exists()
        assert User.objects.filter(pk=hidden.pk).exists()
        assert _logged_deletions(hidden.pk) == []

    @pytest.mark.parametrize("chosen", ["only-the-promoted", "with-another"])
    def test_an_account_promoted_just_before_the_lock_is_neither_logged_nor_counted_as_deleted(
        self, client, monkeypatch, facility, admin_user, staff_user, chosen
    ):
        """Django's action counts and logs before it deletes; the lock comes before both (Refs #3258)."""
        other = User.objects.create_user(
            username="http-deletion-late", password="x" * 40, facility=facility, role=User.Role.STAFF
        )
        pks = [staff_user.pk] + ([other.pk] if chosen == "with-another" else [])
        client.force_login(admin_user)
        page = _delete_action(client, pks)
        original_facility_ids = admin_mixins._configuration_facility_ids
        read_first: list[set] = []

        def promote_after_the_first_read(objects):
            # Runs right after the deletion read its rows and before it locks them.
            if not read_first:
                read_first.append({obj.pk for obj in objects})
                User.objects.filter(pk=staff_user.pk).update(role=User.Role.SUPER_ADMIN)
            return original_facility_ids(objects)

        monkeypatch.setattr(admin_mixins, "_configuration_facility_ids", promote_after_the_first_read)

        response = _delete_action(client, pks, confirm=page)

        assert read_first == [set(pks)]
        assert response.status_code == 302
        assert response["Location"] == _USER_CHANGELIST
        if chosen == "with-another":
            assert _notices(response) == [_SKIPPED, _DELETED]
            assert not User.objects.filter(pk=other.pk).exists()
            assert _logged_deletions(other.pk) == [admin_user.pk]
            assert _deletion_rows(other.pk) == [(facility.pk, "User")]
        else:
            assert _notices(response) == [_SKIPPED]
            assert User.objects.filter(pk=other.pk).exists()
        assert User.objects.get(pk=staff_user.pk).role == User.Role.SUPER_ADMIN
        assert _logged_deletions(staff_user.pk) == []
        assert _deletion_rows(staff_user.pk) == []

    def test_a_posted_account_the_confirmation_page_did_not_list_is_not_deleted(
        self, client, facility, admin_user, staff_user
    ):
        """Only the confirmed rows are deleted, also when a further reachable account is posted with them."""
        unconfirmed = User.objects.create_user(
            username="http-deletion-unconfirmed", password="x" * 40, facility=facility, role=User.Role.STAFF
        )
        client.force_login(admin_user)
        page = _delete_action(client, [staff_user.pk])

        response = _delete_action(client, [staff_user.pk, unconfirmed.pk], confirm=page)

        assert response.status_code == 302
        assert _notices(response) == [_DELETED]
        assert not User.objects.filter(pk=staff_user.pk).exists()
        assert User.objects.filter(pk=unconfirmed.pk).exists()
        assert _logged_deletions(unconfirmed.pk) == []
        assert _deletion_rows(unconfirmed.pk) == []

    def test_a_confirmation_page_stays_valid_whatever_other_pages_were_opened_since(
        self, client, facility, admin_user, staff_user
    ):
        """The listing is signed into the page's form, so no later page displaces it."""
        others = [
            User.objects.create_user(
                username=f"http-deletion-page-{number}", password="x" * 40, facility=facility, role=User.Role.STAFF
            )
            for number in range(21)
        ]
        client.force_login(admin_user)
        page = _delete_action(client, [staff_user.pk])
        for other in others:
            assert _delete_action(client, [other.pk]).status_code == 200
        User.objects.filter(pk=staff_user.pk).update(role=User.Role.SUPER_ADMIN)

        response = _delete_action(client, [staff_user.pk], confirm=page)

        assert response.status_code == 302
        assert _notices(response) == [_SKIPPED]
        assert User.objects.filter(pk=staff_user.pk).exists()
        assert _logged_deletions(staff_user.pk) == []

    def test_confirmation_after_login_requires_current_csrf_and_new_selection(self, admin_user, staff_user):
        session = HttpClient(enforce_csrf_checks=True, HTTP_ACCEPT_LANGUAGE="de")

        def token(response):
            assert response.status_code == 200
            match = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', response.content.decode())
            assert match
            return match.group(1)

        def login():
            credentials = {
                "username": admin_user.username,
                "password": "testpass123",
                "csrfmiddlewaretoken": token(session.get("/login/")),
            }
            assert session.post("/login/", credentials).status_code == 302
            return token(session.get(_USER_CHANGELIST))

        data = {"action": "delete_selected", ACTION_CHECKBOX_NAME: [str(staff_user.pk)], "csrfmiddlewaretoken": login()}
        page = session.post(_USER_CHANGELIST, data)
        old = token(page)
        proof = _proof(page)
        assert proof
        assert session.post("/logout/", {"csrfmiddlewaretoken": old}).status_code == 302
        current = login()

        data.update({"post": "yes", _PROOF_FIELD: proof, "csrfmiddlewaretoken": old})
        stale = session.post(_USER_CHANGELIST, data)
        assert stale.status_code == 403
        assert "403_csrf.html" in [template.name for template in stale.templates]

        data["csrfmiddlewaretoken"] = current
        fresh = session.post(_USER_CHANGELIST, data)
        assert fresh.status_code == 200
        assert _proof(fresh) and _proof(fresh) != proof
        assert _ASK_AGAIN in _notices(fresh)
        assert User.objects.filter(pk=staff_user.pk).exists()
        assert _logged_deletions(staff_user.pk) == []

    @pytest.mark.parametrize("proof", ["missing", "forged", "of another admin", "of another session"])
    def test_without_a_valid_proof_nothing_is_deleted_and_the_page_asks_again(
        self, client, facility, admin_user, staff_user, proof
    ):
        client.force_login(admin_user)
        assert _delete_action(client, [staff_user.pk]).status_code == 200
        data = {"action": "delete_selected", "post": "yes", ACTION_CHECKBOX_NAME: [str(staff_user.pk)]}
        if proof == "forged":
            data[_PROOF_FIELD] = "not-a-signed-listing"
        elif proof == "of another session":
            previous = HttpClient()
            previous.force_login(admin_user)
            previous_proof = _proof(_delete_action(previous, [staff_user.pk]))
            assert previous_proof
            data[_PROOF_FIELD] = previous_proof
        elif proof == "of another admin":
            another = User.objects.create_user(
                username="http-deletion-admin", password="x" * 40, facility=facility, role=User.Role.FACILITY_ADMIN
            )
            another_client = HttpClient()
            another_client.force_login(another)
            listed_to_another = _proof(_delete_action(another_client, [staff_user.pk]))
            assert listed_to_another
            data[_PROOF_FIELD] = listed_to_another

        asked_again = client.post(_USER_CHANGELIST, data, HTTP_ACCEPT_LANGUAGE="de")

        assert asked_again.status_code == 200
        assert _notices(asked_again) == [_ASK_AGAIN]
        assert _proof(asked_again) is not None
        assert {obj.pk for obj in asked_again.context["queryset"]} == {staff_user.pk}
        assert User.objects.filter(pk=staff_user.pk).exists()
        assert _logged_deletions(staff_user.pk) == []

        response = _delete_action(client, [staff_user.pk], confirm=asked_again)
        assert response.status_code == 302
        assert _notices(response) == [_DELETED]
        assert not User.objects.filter(pk=staff_user.pk).exists()
        assert _logged_deletions(staff_user.pk) == [admin_user.pk]


@pytest.mark.django_db
class TestAccountDeletionLocksInTheSharedOrder:
    """The lock statements of an account deletion, in the order they reach
    the database: the FOR NO KEY UPDATE of the referring records by model and
    of the account, the chain lock, and only then the audit row."""

    @pytest.mark.parametrize("deletion", ["bulk", "single"])
    def test_records_come_before_the_account_and_the_account_before_the_chain_lock(
        self, rf, facility, super_admin_user, deletion
    ):
        account = User.objects.create_user(
            username="account-deletion-order", password="x" * 40, facility=facility, role=User.Role.STAFF
        )
        person = Client.objects.create(
            facility=facility,
            pseudonym="Created by the account",
            contact_stage=Client.ContactStage.IDENTIFIED,
            created_by=account,
        )
        task = WorkItem.objects.create(
            facility=facility,
            item_type=WorkItem.ItemType.TASK,
            status=WorkItem.Status.OPEN,
            title="Assigned to the account",
            assigned_to=account,
        )
        model_admin = UserAdmin(User, anlaufstelle_admin_site)
        request = _admin_request(rf, super_admin_user)

        with CaptureQueriesContext(connection) as captured:
            if deletion == "bulk":
                model_admin.delete_queryset(request, User.objects.filter(pk=account.pk))
            else:
                model_admin.delete_model(request, User.objects.get(pk=account.pk))

        steps = []
        for query in captured.captured_queries:
            sql = query["sql"]
            if "FOR NO KEY UPDATE" in sql:
                steps.append(sql.split(' FROM "', 1)[1].split('"', 1)[0])
            elif "pg_advisory_xact_lock(hashtext(" in sql:
                steps.append("chain lock")
            elif sql.startswith('INSERT INTO "core_auditlog"'):
                steps.append("audit row")
        # The order is fixed up to the chain lock, and no FOR NO KEY UPDATE
        # follows it. Only that lock clause is captured: a later FOR UPDATE,
        # or the row lock an UPDATE or DELETE takes, does not show here.
        assert steps[:7] == [
            "core_client",
            "core_case",
            "core_event",
            "core_episode",
            "core_workitem",
            "core_user",
            "chain lock",
        ], steps
        assert "audit row" in steps[7:] and set(steps[7:]) <= {"chain lock", "audit row"}, steps
        assert not User.objects.filter(pk=account.pk).exists()
        person.refresh_from_db()
        task.refresh_from_db()
        assert person.created_by_id is None and task.assigned_to_id is None


@pytest.mark.django_db(transaction=True)
class TestAuditPruneAgainstAnAccountDeletion:
    """A super admin deletes an account that a person or a work item still
    refers to. The deletion clears that reference. The audit prune of the
    facility locks the same record, named by an expired entry, before it
    asks for the chain lock."""

    @pytest.mark.parametrize("deletion", ["bulk", "single"])
    @pytest.mark.parametrize("record", ["person", "work_item"])
    def test_both_transactions_commit_and_the_chain_stays_intact(
        self, rf, organization, super_admin_user, monkeypatch, deletion, record
    ):
        facility = Facility.objects.create(organization=organization, name="Account deletion lock order")
        record_id = uuid.uuid4()
        # The expired entries come first: the chain keeps timestamps increasing.
        settings_obj = _expired_rows(
            facility, 3, target_ids=[record_id], target_type="Client" if record == "person" else "WorkItem"
        )
        account = User.objects.create_user(
            username="account-deletion-lock-order",
            password="x" * 40,
            facility=facility,
            role=User.Role.STAFF,
        )
        if record == "person":
            Client.objects.create(
                pk=record_id,
                facility=facility,
                pseudonym="Created by the account",
                contact_stage=Client.ContactStage.IDENTIFIED,
                created_by=account,
            )
            model, reference = Client, "created_by_id"
        else:
            WorkItem.objects.create(
                pk=record_id,
                facility=facility,
                item_type=WorkItem.ItemType.TASK,
                status=WorkItem.Status.OPEN,
                title="Assigned to the account",
                assigned_to=account,
            )
            model, reference = WorkItem, "assigned_to_id"
        # Precondition: no audit row names the account. The append-only
        # trigger rejects the deletion of an account that one still names.
        assert not AuditLog.objects.filter(Q(user=account) | Q(actor=account)).exists()
        assert verify_chain(facility).ok

        writer_ready = threading.Event()
        prune_finished = threading.Event()
        observed: dict[str, object] = {}
        pids: dict[str, int] = {}
        original_latest_link = chain_module._latest_link

        def observed_latest_link(facility_id):
            # The pause: the deletion holds the chain lock of its audit row;
            # the row is not written and the account not deleted yet.
            if threading.current_thread().name == _WRITER and not writer_ready.is_set():
                writer_ready.set()
                observed["prune_met"] = _wait_until(
                    lambda: prune_finished.is_set() or _is_waiting_for_lock(pids.get(_PRUNE, -1))
                )
                observed["prune_waited"] = not prune_finished.is_set()
            return original_latest_link(facility_id)

        monkeypatch.setattr(chain_module, "_latest_link", observed_latest_link)

        def account_deletion():
            request = _admin_request(rf, super_admin_user)
            model_admin = UserAdmin(User, anlaufstelle_admin_site)
            if deletion == "bulk":
                model_admin.delete_queryset(request, User.objects.filter(pk=account.pk))
            else:
                model_admin.delete_model(request, User.objects.get(pk=account.pk))
            return "deleted"

        def prune():
            pids[_PRUNE] = _session_pid()
            try:
                return prune_auditlog(facility, settings_obj)
            finally:
                prune_finished.set()

        _pids, outcome = _run_pair(account_deletion, prune, writer_ready)

        assert outcome == {_WRITER: "deleted", _PRUNE: {"count": 3}}, outcome
        assert observed["prune_met"] and observed["prune_waited"] is True, observed
        assert not User.objects.filter(pk=account.pk).exists()
        assert getattr(model.objects.get(pk=record_id), reference) is None
        assert _deletion_rows(account.pk) == [(facility.pk, "User")]
        assert AuditLog.objects.filter(facility=facility, action=AuditLog.Action.AUDIT_PRUNE_CHECKPOINT).count() == 1
        chain = verify_chain(facility)
        assert chain.ok, chain.breaks
