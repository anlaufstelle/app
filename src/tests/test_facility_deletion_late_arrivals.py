"""An account or an entry arrives while its facility is being deleted (Refs #3360).

The deletion of a facility or an organization in the admin locks the accounts
it clears, then the facility rows, then its audit chain. A new account does not
need any of these locks: its foreign key takes ``FOR KEY SHARE`` on the
facility, which the lock of the deletion allows. It can commit at any moment
until the facility row itself is deleted.

Whatever arrives, the deletion either clears only accounts it holds or leaves
everything as it was and says so. The audit entries of the facility stay
append-only: one that arrives refuses the deletion.
"""

from datetime import time
from unittest.mock import patch

import pytest
from django.contrib import messages as message_levels
from django.contrib.admin.helpers import ACTION_CHECKBOX_NAME
from django.contrib.admin.models import DELETION, LogEntry
from django.core import mail
from django.db import DataError, IntegrityError, connection, transaction
from django.urls import reverse
from django.utils import timezone

from core.models import (
    AuditLog,
    DocumentType,
    EncryptedTOTPDevice,
    Facility,
    Organization,
    ShiftHandoverNote,
    TimeFilter,
    User,
)
from core.services.audit.chain import verify_chain
from core.services.case.handover_note import Shift, save_note
from core.services.security.mfa import disable_mfa
from core.services.system import bypass_replication_triggers
from core.services.user_access import create_invited_user
from tests._field_deletion_helpers import PROOF_FIELD as _PROOF_FIELD
from tests._field_deletion_helpers import listing_proof as _proof
from tests._field_deletion_helpers import response_notices as _notices
from tests._lock_cycle_helpers import DEADLOCK, Session, run_in_another_session, run_sessions
from tests.test_account_change_lock_cycles import (
    CHANGED,
    _browser,
    _is_delete_from,
    _is_insert_into,
    _status,
    _submission,
)
from tests.test_admin_audit_completeness import form_data

pytestmark = [pytest.mark.postgres, pytest.mark.django_db(transaction=True)]

A = AuditLog.Action
REFUSED = (
    302,
    [
        (
            message_levels.ERROR,
            "Die Löschung wurde nicht ausgeführt: Während des Löschens kamen neue Einträge hinzu, die auf die "
            "Auswahl verweisen. Bitte versuchen Sie es erneut.",
        )
    ],
)

routes = pytest.mark.parametrize("route", ["facility", "organization", "selected facilities", "selected organizations"])


def _takes_the_first_gate(sql, params):
    """The deletion has checked its confirmation and holds no row yet."""
    return "pg_advisory_xact_lock(2525" in sql


def _writes_its_entry(sql, params):
    """Every lock is taken; the rows are deleted next."""
    return _is_insert_into("core_auditlog")(sql, params) and A.CONFIG_DELETE in params


_deletes_the_facility = _is_delete_from("core_facility")


@pytest.fixture
def closed():
    """A facility the admin may delete: without settings, which nobody deletes there, and without audit entries."""
    facility = Facility.objects.create(
        organization=Organization.objects.create(name="Closed organization"), name="Closed facility"
    )
    DocumentType.objects.create(facility=facility, name="Contact")
    User.objects.create_user(username="staying", role=User.Role.SUPER_ADMIN, facility=facility)
    return facility


def _deletion(system_admin, closed, route):
    """The confirmed deletion as a job; it returns the status and the notices of the page."""
    target = closed.organization if "organization" in route else closed
    model = target._meta.model_name
    browser = _browser(system_admin)
    browser.defaults["HTTP_ACCEPT_LANGUAGE"] = "de"
    if route.startswith("selected"):
        path = reverse(f"admin:core_{model}_changelist")
        data = {"action": "delete_selected", ACTION_CHECKBOX_NAME: [str(target.pk)]}
        data |= {"post": "yes", _PROOF_FIELD: _proof(browser.post(path, data))}
    else:
        path, data = reverse(f"admin:core_{model}_delete", args=[target.pk]), {"post": "yes"}

    def delete():
        response = browser.post(path, data)
        return _status(response), _notices(response)

    return delete


def _late_account(closed):
    return User.objects.create_user(username="arriving", role=User.Role.SUPER_ADMIN, facility=closed)


def _assert_deleted(closed):
    assert not Facility.objects.filter(pk=closed.pk).exists()
    assert not DocumentType.objects.filter(facility_id=closed.pk).exists()
    assert set(User.objects.values_list("facility", flat=True)) == {None}


def _assert_untouched(closed, accounts):
    """No part of the deletion remains, neither its rows nor the entry about it."""
    assert Facility.objects.get(pk=closed.pk).organization == closed.organization
    assert DocumentType.objects.filter(facility=closed).exists()
    assert set(User.objects.filter(facility=closed).values_list("username", flat=True)) == accounts
    assert not AuditLog.objects.filter(action=A.CONFIG_DELETE).exists()
    assert not LogEntry.objects.filter(action_flag=DELETION).exists()
    for scope in (closed, None):
        chain = verify_chain(scope)
        assert chain.ok, chain.breaks


def _assignment(system_admin, closed):
    """An account is assigned in the admin, which records it in the facility."""
    assigned = User.objects.create_user(username="assigned", role=User.Role.STAFF)
    browser = _browser(system_admin)
    path = reverse("admin:core_user_change", args=[assigned.pk])
    return _submission(browser, path, form_data(browser.get(path)) | {"facility": str(closed.pk)})


@routes
def test_an_account_assigned_before_the_confirmation_is_sent_refuses_the_deletion(super_admin_user, closed, route):
    """The page listed no audit entry yet; nobody may delete one, but the admin did nothing forbidden."""
    delete = _deletion(super_admin_user, closed, route)
    assert _assignment(super_admin_user, closed)() == CHANGED

    assert delete() == REFUSED
    _assert_untouched(closed, {"staying", "assigned"})


@routes
def test_an_account_assigned_right_before_the_locks_refuses_the_deletion(super_admin_user, closed, route):
    assignment = _assignment(super_admin_user, closed)

    results = run_sessions(
        Session("deletion", _deletion(super_admin_user, closed, route), park_after=_takes_the_first_gate),
        Session("assignment", assignment),
    )

    assert results == {"deletion": REFUSED, "assignment": CHANGED}
    _assert_untouched(closed, {"staying", "assigned"})


@routes
def test_the_deletion_does_not_wait_for_an_account_that_arrived_after_its_locks(super_admin_user, closed, route):
    """Somebody holds the new account and waits for the chain the deletion holds: waiting would close a cycle."""

    def arrive():
        EncryptedTOTPDevice.objects.create(user=_late_account(closed), name="Authenticator", confirmed=True)
        return "arriving"

    def switch_the_second_factor_off():
        return disable_mfa(User.objects.get(username="arriving")) is not None and CHANGED

    results = run_sessions(
        Session("deletion", _deletion(super_admin_user, closed, route), park_after=_writes_its_entry),
        Session("arrival", arrive),
        Session("second factor", switch_the_second_factor_off),
    )

    assert results == {"deletion": REFUSED, "arrival": "arriving", "second factor": CHANGED}
    _assert_untouched(closed, {"staying", "arriving"})


def _names_of_the_free(accounts):
    with transaction.atomic():
        return list(accounts.select_for_update(no_key=True, skip_locked=True).values_list("username", flat=True))


@routes
def test_the_deletion_clears_only_accounts_it_holds(super_admin_user, closed, route):
    """Right before it clears them, another session finds none that it could lock."""
    free = []

    def look_before_the_accounts_are_cleared(execute, sql, params, many, context):
        if sql.startswith('UPDATE "core_user" SET "facility_id" ='):
            accounts = User.objects.filter(facility=closed)
            assert accounts.count() == 2
            free.append(run_in_another_session(lambda: _names_of_the_free(accounts)))
        return execute(sql, params, many, context)

    delete = _deletion(super_admin_user, closed, route)

    def observed():
        with connection.execute_wrapper(look_before_the_accounts_are_cleared):
            return delete()

    results = run_sessions(
        Session("deletion", observed, park_after=_writes_its_entry),
        Session("arrival", lambda: _late_account(closed).username),
    )

    assert results["deletion"][0] == 302, results
    assert [level for level, _text in results["deletion"][1]] == [message_levels.SUCCESS]
    assert free == [[]]
    _assert_deleted(closed)


def _invited(closed):
    """An invitation from the access hub, recorded in the facility."""
    administrator = User.objects.create_user(username="inviting", role=User.Role.FACILITY_ADMIN, facility=closed)

    def invite():
        values = {"username": "arriving", "email": "arriving@example.invalid", "display_name": "Arriving"}
        values |= {"role": User.Role.STAFF, "mfa_required": False, "can_confirm_deletion": False}
        return create_invited_user(facility=closed, actor=administrator, **values).user.username

    return invite


@pytest.mark.parametrize("recorded", [False, True], ids=["account", "account and entry"])
@routes
def test_what_arrives_right_before_the_facility_goes_refuses_the_deletion(super_admin_user, closed, route, recorded):
    """The accounts are cleared and the other rows deleted; only the foreign key still sees the new row."""
    accounts = {"staying", "arriving"} | ({"inviting"} if recorded else set())
    arrival = _invited(closed) if recorded else (lambda: _late_account(closed).username)

    results = run_sessions(
        Session("deletion", _deletion(super_admin_user, closed, route), park_before=_deletes_the_facility),
        Session("arrival", arrival),
    )

    assert results == {"deletion": REFUSED, "arrival": "arriving"}
    _assert_untouched(closed, accounts)


def _note_without_the_gate(window):
    """Insert a note directly; its service takes a gate and would wait for the deletion (Refs #3344)."""
    now = timezone.now()

    def write():
        ShiftHandoverNote.objects.create(
            facility_id=window.facility_id,
            shift_date=timezone.localdate(now),
            time_filter=window,
            window_start=now,
            window_end=now,
            editable_until=now,
        )
        return "written"

    return write


def test_a_row_that_protects_another_one_refuses_the_deletion(super_admin_user, closed):
    """A handover note keeps its time window; Django raises this itself, before it deletes a row."""
    window = TimeFilter.objects.create(facility=closed, label="Day", start_time=time(8), end_time=time(16))

    results = run_sessions(
        Session("deletion", _deletion(super_admin_user, closed, "facility"), park_after=_writes_its_entry),
        Session("note", _note_without_the_gate(window)),
    )

    assert results == {"deletion": REFUSED, "note": "written"}
    _assert_untouched(closed, {"staying"})
    assert ShiftHandoverNote.objects.filter(time_filter=window).exists()


def test_a_handover_note_waits_for_the_deletion_and_is_refused(super_admin_user, closed):
    """Saving a note takes the shared gate (Refs #3344), so it cannot arrive in the middle of the deletion."""
    window = TimeFilter.objects.create(facility=closed, label="Day", start_time=time(8), end_time=time(16))
    author = User.objects.create_user(username="writing", role=User.Role.STAFF, facility=closed)
    during = timezone.localtime().replace(hour=9)

    def write():
        save_note(closed, Shift(shift_date=during.date(), time_filter=window), author, "Quiet day", now=during)
        return "written"

    results = run_sessions(
        Session("deletion", _deletion(super_admin_user, closed, "facility"), park_after=_writes_its_entry),
        Session("note", write),
    )

    assert results["deletion"][0] == 302, results
    assert [level for level, _text in results["deletion"][1]] == [message_levels.SUCCESS]
    assert results["note"] == "ValidationError:None:['Die Einrichtung ist nicht mehr vorhanden.']"
    _assert_deleted(closed)
    assert not ShiftHandoverNote.objects.exists()


def _deletion_next_to_a_new_note(super_admin_user, closed, route, aborted):
    """Each side waits for the other one; PostgreSQL aborts the one that looks for the cycle.

    The deletion has removed the time window and wants the facility. The note
    refers to both: at commit it holds the facility and waits for the window.
    The one that is not aborted looks for a cycle long after the other one.
    """
    window = TimeFilter.objects.create(facility=closed, label="Day", start_time=time(8), end_time=time(16))
    timeouts = {"deletion": "15s", "note": "15s", aborted: "3s"}
    return run_sessions(
        Session(
            "deletion",
            _deletion(super_admin_user, closed, route),
            park_before=_deletes_the_facility,
            deadlock_timeout=timeouts["deletion"],
        ),
        Session("note", _note_without_the_gate(window), deadlock_timeout=timeouts["note"]),
    )


@routes
def test_a_note_that_closes_a_cycle_refuses_the_deletion(super_admin_user, closed, route):
    """The database aborts the deletion."""
    results = _deletion_next_to_a_new_note(super_admin_user, closed, route, aborted="deletion")

    assert results == {"deletion": REFUSED, "note": "written"}
    assert TimeFilter.objects.filter(facility=closed).exists()
    assert ShiftHandoverNote.objects.filter(facility=closed).count() == 1
    _assert_untouched(closed, {"staying"})


@routes
def test_the_deletion_goes_on_if_the_note_is_aborted(super_admin_user, closed, route):
    """The note left nothing behind, so nothing keeps the facility."""
    results = _deletion_next_to_a_new_note(super_admin_user, closed, route, aborted="note")

    assert results["note"] == DEADLOCK
    assert results["deletion"][0] == 302, results
    assert [level for level, _text in results["deletion"][1]] == [message_levels.SUCCESS]
    assert not ShiftHandoverNote.objects.exists()
    _assert_deleted(closed)


def test_any_other_database_error_surfaces(super_admin_user, closed):
    """Only a late arrival is worth another attempt."""

    def fail(execute, sql, params, many, context):
        if _deletes_the_facility(sql, params):
            return execute("SELECT 1 / 0", None, many, context)
        return execute(sql, params, many, context)

    with pytest.raises(DataError), connection.execute_wrapper(fail):
        _deletion(super_admin_user, closed, "facility")()

    _assert_untouched(closed, {"staying"})


class TestAFacilityAdministratorAddsAnAccount:
    """The account always goes to the facility of the administrator, also if the form names none."""

    @pytest.fixture(params=[True, False], ids=["facility chosen", "facility left out"])
    def addition(self, request, closed):
        administrator = User.objects.create_user(username="adding", role=User.Role.FACILITY_ADMIN, facility=closed)
        browser = _browser(administrator)
        browser.defaults["HTTP_ACCEPT_LANGUAGE"] = "de"
        # The sign-in is recorded in the facility; only the audit prune removes that entry.
        with bypass_replication_triggers(["core_auditlog"]):
            AuditLog.objects.filter(facility=closed).delete()
        data = {"username": "arriving", "email": "arriving@example.invalid", "display_name": "Arriving"}
        data |= {"role": User.Role.STAFF, "facility": str(closed.pk) if request.param else ""}

        def add():
            response = browser.post(reverse("admin:core_user_add"), data)
            if _status(response) == 302:
                return CHANGED
            return response.context["adminform"].form.errors.get("facility")

        return add

    @pytest.mark.parametrize("parked", [{"park_after": _writes_its_entry}, {"park_before": _deletes_the_facility}])
    def test_the_deletion_has_begun(self, super_admin_user, closed, addition, parked):
        """The form waits for it; the foreign key would only fail at commit, as a server error."""
        results = run_sessions(
            Session("deletion", _deletion(super_admin_user, closed, "facility"), **parked),
            Session("addition", addition),
        )

        assert results["deletion"][0] == 302, results
        assert [level for level, _text in results["deletion"][1]] == [message_levels.SUCCESS]
        assert results["addition"] == ["Die Einrichtung ist nicht mehr vorhanden."]
        assert not User.objects.filter(username="arriving").exists()
        assert not AuditLog.objects.filter(action__in=[A.USER_CREATED, A.USER_INVITE_SENT]).exists()
        assert mail.outbox == []
        _assert_deleted(closed)
        chain = verify_chain(None)
        assert chain.ok, chain.breaks

    def test_the_account_is_not_stored_yet(self, super_admin_user, closed, addition):
        results = run_sessions(
            Session("addition", addition, park_before=_is_insert_into("core_user")),
            Session("deletion", _deletion(super_admin_user, closed, "facility")),
        )

        assert results == {"addition": CHANGED, "deletion": REFUSED}
        _assert_untouched(closed, {"staying", "adding", "arriving"})


class TestAFacilityAdministratorInvitesAnAccount:
    """The access hub takes no lock on the facility; it looks after its commit has failed."""

    @pytest.fixture
    def invitation(self, closed):
        administrator = User.objects.create_user(username="inviting", role=User.Role.FACILITY_ADMIN, facility=closed)
        browser = _browser(administrator)
        browser.defaults["HTTP_ACCEPT_LANGUAGE"] = "de"
        # The sign-in is recorded in the facility; only the audit prune removes that entry.
        with bypass_replication_triggers(["core_auditlog"]):
            AuditLog.objects.filter(facility=closed).delete()
        data = {"username": "arriving", "email": "arriving@example.invalid", "display_name": "Arriving"}
        data |= {"role": User.Role.STAFF, "can_confirm_deletion": "role"}

        def invite():
            response = browser.post(reverse("core:user_access_create"), data)
            if _status(response) == 302:
                return CHANGED
            assert response.context["form"]["username"].value() == "arriving"
            return response.context["form"].non_field_errors()

        return invite

    @staticmethod
    def _assert_not_invited(closed, results):
        assert results["deletion"][0] == 302, results
        assert [level for level, _text in results["deletion"][1]] == [message_levels.SUCCESS]
        assert results["invitation"] == ["Die Einrichtung ist nicht mehr vorhanden."]
        assert not User.objects.filter(username="arriving").exists()
        assert not AuditLog.objects.filter(action__in=[A.USER_CREATED, A.USER_INVITE_SENT]).exists()
        assert mail.outbox == []
        _assert_deleted(closed)
        chain = verify_chain(None)
        assert chain.ok, chain.breaks

    def test_the_facility_is_deleted_first(self, super_admin_user, closed, invitation):
        """The foreign key only fails at commit, as a server error."""
        results = run_sessions(
            Session("deletion", _deletion(super_admin_user, closed, "facility"), park_after=_deletes_the_facility),
            Session("invitation", invitation),
        )

        self._assert_not_invited(closed, results)

    @pytest.mark.parametrize(
        "parked",
        [{"park_before": _is_insert_into("core_user")}, {"park_after": _is_insert_into("core_auditlog")}],
        ids=["account not stored", "account and entry not committed"],
    )
    def test_the_facility_is_deleted_meanwhile(self, super_admin_user, closed, invitation, parked):
        results = run_sessions(
            Session("invitation", invitation, **parked),
            Session("deletion", _deletion(super_admin_user, closed, "facility")),
            release=["deletion", "invitation"],
        )

        self._assert_not_invited(closed, results)

    def test_an_invitation_committed_first_refuses_the_deletion(self, super_admin_user, closed, invitation):
        results = run_sessions(
            Session("deletion", _deletion(super_admin_user, closed, "facility"), park_after=_writes_its_entry),
            Session("invitation", invitation),
        )

        assert results == {"deletion": REFUSED, "invitation": CHANGED}
        assert len(mail.outbox) == 1
        _assert_untouched(closed, {"staying", "inviting", "arriving"})

    def test_any_other_violated_constraint_surfaces(self, closed, invitation):
        with patch.object(User, "save", side_effect=IntegrityError("another constraint")):
            with pytest.raises(IntegrityError, match="another constraint"):
                invitation()
