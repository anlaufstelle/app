"""``manage.py unlock`` under the restricted database role of the application (#3356).

The command has no request that names the facility, so the row level security
of the audit log refused the entry. The default test role bypasses it.
"""

import pytest
from django.core.management import call_command
from django.db import transaction

from core.models import AuditLog, User
from core.services.security import login_lockout
from tests.test_rls_functional import as_rls_role, rls_test_role  # noqa: F401

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.postgres]


def _locked_account(facility, username="locked"):
    user = User.objects.create_user(username=username, password="anything", role=User.Role.STAFF, facility=facility)
    for _ in range(login_lockout.LOCKOUT_THRESHOLD):
        AuditLog.objects.create(facility=facility, user=user, action=AuditLog.Action.LOGIN_FAILED)
    assert login_lockout.is_locked(user)
    return user


def _facility_context(cur):
    cur.execute("SELECT current_setting('app.current_facility_id', true), current_setting('app.is_super_admin', true)")
    return tuple(value or "" for value in cur.fetchone())


def _unlocks(user):
    return list(
        AuditLog.objects.filter(user=user, action=AuditLog.Action.LOGIN_UNLOCK).values_list("facility_id", "detail")
    )


CLI_DETAIL = {"unlocked_by": None, "trigger": "cli"}


@pytest.mark.parametrize("caller", ["none", "other"])
def test_unlock_writes_to_the_facility_of_the_account(rls_test_role, facility, second_facility, caller):  # noqa: F811
    user = _locked_account(facility)
    before = str(second_facility.pk) if caller == "other" else ""

    with as_rls_role(rls_test_role, facility_id=before) as cur:
        call_command("unlock", user.username)
        # The facility of the account must not stay on the connection.
        assert _facility_context(cur) == (before, "")

    assert _unlocks(user) == [(facility.pk, CLI_DETAIL)]
    assert not login_lockout.is_locked(user)


def test_unlock_inside_a_transaction_gives_the_context_back(rls_test_role, facility, second_facility):  # noqa: F811
    user = _locked_account(facility)
    before = str(second_facility.pk)

    with as_rls_role(rls_test_role, facility_id=before) as cur, transaction.atomic():
        call_command("unlock", user.username)
        assert _facility_context(cur) == (before, "")

    assert _unlocks(user) == [(facility.pk, CLI_DETAIL)]


def test_unlock_of_an_account_without_a_facility(rls_test_role, facility):  # noqa: F811
    """An account keeps its role when its facility is deleted; the entry goes to the system chain."""
    user = _locked_account(None)

    with as_rls_role(rls_test_role, facility_id=facility.pk) as cur:
        call_command("unlock", user.username)
        assert _facility_context(cur) == (str(facility.pk), "")

    assert _unlocks(user) == [(None, CLI_DETAIL)]
    assert not login_lockout.is_locked(user)


def test_unlock_of_a_system_account_writes_nothing(rls_test_role, super_admin_user):  # noqa: F811
    with as_rls_role(rls_test_role, facility_id=""):
        call_command("unlock", super_admin_user.username)

    assert _unlocks(super_admin_user) == []


def test_entry_continues_the_chain_of_the_facility(rls_test_role, facility):  # noqa: F811
    user = _locked_account(facility)
    last = AuditLog.objects.filter(facility=facility).order_by("-timestamp", "-pk").first()

    with as_rls_role(rls_test_role, facility_id=""):
        call_command("unlock", user.username)

    assert AuditLog.objects.get(user=user, action=AuditLog.Action.LOGIN_UNLOCK).prev_hash == last.entry_hash


def test_failed_entry_leaves_the_context_of_the_caller(rls_test_role, facility, monkeypatch):  # noqa: F811
    user = _locked_account(facility)

    def refuse(*_args, **_kwargs):
        raise RuntimeError("no entry")

    monkeypatch.setattr(login_lockout, "audit_event", refuse)
    with as_rls_role(rls_test_role, facility_id="") as cur:
        with pytest.raises(RuntimeError, match="no entry"):
            call_command("unlock", user.username)
        assert _facility_context(cur) == ("", "")

    assert _unlocks(user) == []
