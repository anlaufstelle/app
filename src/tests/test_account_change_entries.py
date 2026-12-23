"""One change of an account, one entry and one invalidation of the offline access (Refs #3356).

Two receivers compare the account before and after ``save()``: one records a
new role, a deactivation, the mandatory second factor and the right to approve
deletions, the other ends the offline access. They have to compare what this
``save()`` writes. A person who signs in saves ``last_login`` of an account that
was read before; an administrator who changed the role meanwhile was then
followed by a second entry that claims the change was taken back.

The opposite must not happen either: whatever ``save()`` stores in one of the
four columns has its entry, also if somebody else wrote the column in between.
"""

import pytest
from django.contrib.sessions.backends.db import SessionStore
from django.contrib.sessions.models import Session as StoredSession
from django.db import transaction
from django.test import Client as HttpClient
from django.urls import reverse
from django.utils import timezone

from core.models import AuditLog, User
from core.services.audit.chain import verify_chain
from tests._lock_cycle_helpers import Session, run_sessions
from tests.test_account_change_lock_cycles import CHANGED, PASSWORD, _is_update_of, _status
from tests.test_account_permission_races import _meanwhile

pytestmark = [pytest.mark.postgres, pytest.mark.django_db(transaction=True)]

A = AuditLog.Action

# The stored value, the one an outdated instance still holds, and the entry a change to the stored one writes.
WATCHED = {
    "role": (User.Role.ASSISTANT, User.Role.LEAD, [A.USER_ROLE_CHANGED]),
    "is_active": (True, False, []),
    "mfa_required": (True, False, []),
    "can_confirm_deletion": (True, False, [A.DELETION_CONFIRMER_CHANGED]),
}
watched_columns = pytest.mark.parametrize("column", WATCHED)
in_a_transaction = pytest.mark.parametrize("atomic", [False, True], ids=["autocommit", "transaction"])


@pytest.fixture
def account(facility):
    return User.objects.create_user(
        username="own",
        password=PASSWORD,
        facility=facility,
        role=User.Role.LEAD,
        # Otherwise the first sign-in saves the account a second time.
        mfa_setup_deadline=timezone.now(),
    )


def _changes(account):
    """Every entry about one of the four columns: the action and what it says about old and new."""
    entries = AuditLog.objects.filter(
        action__in=[A.USER_ROLE_CHANGED, A.DELETION_CONFIRMER_CHANGED, A.USER_DEACTIVATED, A.USER_ACCESS_UPDATED],
        target_id=str(account.pk),
    )
    names = ("old_role", "new_role", "old_value", "new_value", "changed_fields")
    return [
        (entry.action, *(entry.detail[name] for name in names if name in entry.detail))
        for entry in entries.order_by("timestamp")
    ]


def _signed_in_elsewhere(account):
    session = SessionStore()
    session["_auth_user_id"] = str(account.pk)
    session.save()
    return session.session_key


def _outdated(account, column):
    """An instance read before somebody else stored the new value, and offline access gained since."""
    new, old, entry = WATCHED[column]
    User.objects.filter(pk=account.pk).update(**{column: old})
    instance = User.objects.get(pk=account.pk)
    _meanwhile(account, **{column: new})()
    assert [action for action, *_rest in _changes(account)] == entry
    User.objects.filter(pk=account.pk).update(offline_key_salt="salt-since-then")
    return instance, new, _signed_in_elsewhere(account)


class TestASaveThatDoesNotWriteTheColumn:
    @watched_columns
    def test_records_nothing_and_keeps_the_offline_access(self, account, column):
        instance, new, session = _outdated(account, column)
        before = _changes(account)

        instance.last_login = timezone.now()
        instance.save(update_fields=["last_login"])

        stored = User.objects.get(pk=account.pk)
        assert getattr(stored, column) == new
        assert _changes(account) == before
        assert stored.offline_key_salt == "salt-since-then"
        assert StoredSession.objects.filter(session_key=session).exists()

    @watched_columns
    def test_an_instance_without_the_column(self, account, column):
        """Django writes only the loaded columns of such an instance, also without ``update_fields``."""
        _instance, new, session = _outdated(account, column)
        before = _changes(account)
        instance = User.objects.only("display_name").get(pk=account.pk)

        instance.display_name = "Edited"
        instance.save()

        stored = User.objects.get(pk=account.pk)
        assert (getattr(stored, column), stored.display_name) == (new, "Edited")
        assert _changes(account) == before
        assert stored.offline_key_salt == "salt-since-then"
        assert StoredSession.objects.filter(session_key=session).exists()

    @pytest.mark.parametrize("waiting", [False, True], ids=["committed", "waiting"])
    @pytest.mark.parametrize(
        ("column", "value", "entry"),
        [
            ("role", User.Role.ASSISTANT, (A.USER_ROLE_CHANGED, "lead", "assistant")),
            ("can_confirm_deletion", True, (A.DELETION_CONFIRMER_CHANGED, False, True)),
            ("mfa_required", True, None),
            ("is_active", False, (A.USER_DEACTIVATED,)),
        ],
        ids=["role", "right to approve", "second factor", "deactivated"],
    )
    def test_the_person_signs_in_while_the_administration_changes_the_account(
        self, account, column, value, entry, waiting
    ):
        """The sign-in has read the account and is about to save ``last_login``."""
        browser = HttpClient(raise_request_exception=False)
        data = {"username": "own", "password": PASSWORD}
        elsewhere = _signed_in_elsewhere(account)

        def sign_in():
            return _status(browser.post(reverse("login"), data))

        change = _meanwhile(account, **{column: value})
        if waiting:
            sessions = [
                Session("administration", transaction.atomic(change), park_after=_is_update_of("core_user")),
                Session("sign-in", sign_in),
            ]
        else:
            sessions = [
                Session("sign-in", sign_in, park_before=_is_update_of("core_user")),
                Session("administration", change),
            ]
        results = run_sessions(*sessions)

        assert results == {"sign-in": 302, "administration": CHANGED}
        stored = User.objects.get(pk=account.pk)
        assert getattr(stored, column) == value
        assert stored.last_login is not None
        assert _changes(account) == ([entry] if entry else [])
        # The change itself ends the offline access, and only a change that has to.
        ends_access = column in ("role", "is_active")
        assert StoredSession.objects.filter(session_key=elsewhere).exists() is not ends_access
        chain = verify_chain(account.facility)
        assert chain.ok, chain.breaks


class TestASaveThatWritesTheColumn:
    @pytest.mark.parametrize("narrow", [True, False], ids=["named column", "whole account"])
    @pytest.mark.parametrize(
        ("column", "value", "entry"),
        [
            ("role", User.Role.STAFF, (A.USER_ROLE_CHANGED, "lead", "staff")),
            ("is_active", False, (A.USER_DEACTIVATED,)),
            ("can_confirm_deletion", True, (A.DELETION_CONFIRMER_CHANGED, False, True)),
            ("mfa_required", True, (A.USER_ACCESS_UPDATED, ["mfa_required"])),
        ],
        ids=["role", "deactivated", "right to approve", "second factor"],
    )
    def test_is_recorded(self, account, column, value, entry, narrow):
        User.objects.filter(pk=account.pk).update(offline_key_salt="salt-before")
        session = _signed_in_elsewhere(account)

        account = User.objects.get(pk=account.pk)
        setattr(account, column, value)
        account.save(**({"update_fields": [column]} if narrow else {}))

        # ``mfa_required`` alone is recorded by whoever saves it (Refs #2172).
        assert _changes(account) == ([] if narrow and column == "mfa_required" else [entry])
        ends_access = column in ("role", "is_active")
        assert User.objects.get(pk=account.pk).offline_key_salt == ("" if ends_access else "salt-before")
        assert StoredSession.objects.filter(session_key=session).exists() is not ends_access

    @pytest.mark.parametrize(
        ("column", "entry"),
        [
            ("role", (A.USER_ROLE_CHANGED, "assistant", "lead")),
            ("is_active", (A.USER_DEACTIVATED,)),
            ("mfa_required", (A.USER_ACCESS_UPDATED, ["mfa_required"])),
            ("can_confirm_deletion", (A.DELETION_CONFIRMER_CHANGED, True, False)),
        ],
    )
    def test_an_outdated_account_saved_as_a_whole_is_a_change_back(self, account, column, entry):
        """The old value is stored again, so this entry is a true one."""
        instance, _new, session = _outdated(account, column)
        before = _changes(account)

        instance.save()

        stored = User.objects.get(pk=account.pk)
        assert getattr(stored, column) == WATCHED[column][1]
        assert _changes(account) == [*before, entry]
        ends_access = column in ("role", "is_active")
        assert StoredSession.objects.filter(session_key=session).exists() is not ends_access


def _saving(account, atomic, **values):
    def save():
        instance = User.objects.get(pk=account.pk)
        for name, value in values.items():
            setattr(instance, name, value)
        instance.save(**({"update_fields": list(values)} if values else {}))
        return CHANGED

    return transaction.atomic(save) if atomic else save


class TestTwoSavesMeet:
    """Between the comparison and the UPDATE nobody else may change the column."""

    @in_a_transaction
    @pytest.mark.parametrize("values", [{}, {"role": User.Role.STAFF}], ids=["whole account", "named column"])
    def test_the_entries_lead_from_the_first_to_the_stored_role(self, account, values, atomic):
        results = run_sessions(
            Session("first", _saving(account, atomic, **values), park_before=_is_update_of("core_user")),
            Session("second", _saving(account, atomic, role=User.Role.ASSISTANT)),
        )

        assert results == {"first": CHANGED, "second": CHANGED}
        role = User.Role.LEAD
        for action, old, new in _changes(account):
            assert (action, old) == (A.USER_ROLE_CHANGED, role)
            role = new
        assert User.objects.get(pk=account.pk).role == role
        chain = verify_chain(account.facility)
        assert chain.ok, chain.breaks

    @in_a_transaction
    def test_an_account_that_is_active_again_has_no_offline_access_left(self, account, atomic):
        """One saves the whole account, one deactivates it: whoever is last, the access from before is gone."""
        User.objects.filter(pk=account.pk).update(offline_key_salt="salt-before")
        session = _signed_in_elsewhere(account)

        results = run_sessions(
            Session("first", _saving(account, atomic), park_before=_is_update_of("core_user")),
            Session("second", _saving(account, atomic, is_active=False)),
        )

        assert results == {"first": CHANGED, "second": CHANGED}
        stored = User.objects.get(pk=account.pk)
        assert (stored.is_active, stored.offline_key_salt) == (False, "")
        assert not StoredSession.objects.filter(session_key=session).exists()
        assert _changes(account) == [(A.USER_DEACTIVATED,)]
