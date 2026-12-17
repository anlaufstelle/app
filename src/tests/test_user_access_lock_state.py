"""The list and the detail of the user administration agree on a lock (Refs #3316).

A system account writes its failed logins to the system chain. Demoted, it
is an account of its facility again; the list reads under the facility's
row level security, which hides those rows, while the detail counts them.
"""

from unittest.mock import patch

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from core.models import AuditLog, User
from core.services.audit import audit_event
from core.services.security import LOCKOUT_THRESHOLD, is_locked, login_lockout, unlock
from core.services.user_access import list_user_access
from tests.test_rls_functional import as_rls_role, rls_test_role  # noqa: F401

pytestmark = pytest.mark.django_db
A = AuditLog.Action


def _failures(account, count, facility):
    for _ in range(count):
        audit_event(A.LOGIN_FAILED, user=account, facility=facility)


def _facility_view(rls_test_role, facility, account):  # noqa: F811
    """Lock state of the list and of the detail, read as the facility admin's request reads."""
    with as_rls_role(rls_test_role, facility_id=facility.pk) as cursor:
        cursor.execute("SELECT set_config('app.is_super_admin', '', false)")
        listed = {row.user.pk: row.is_locked for row in list_user_access(facility)}
        detail = is_locked(account)
    return listed, detail


@pytest.mark.parametrize("central", [LOCKOUT_THRESHOLD, 4], ids=["central", "central-and-facility"])
def test_list_and_detail_agree_on_a_demoted_account(
    facility,
    admin_user,
    staff_user,
    second_facility_user,
    central,
    rls_test_role,  # noqa: F811
):
    account = User.objects.create_user(username="private-locked-name", role=User.Role.SUPER_ADMIN, facility=facility)
    hidden = User.objects.create_user(username="private-hidden-name", role=User.Role.SUPER_ADMIN, facility=facility)
    _failures(account, central, None)
    _failures(hidden, LOCKOUT_THRESHOLD, None)
    _failures(second_facility_user, LOCKOUT_THRESHOLD, second_facility_user.facility)
    User.objects.filter(pk=account.pk).update(role=User.Role.STAFF)
    account.refresh_from_db()
    _failures(account, LOCKOUT_THRESHOLD - central, facility)

    listed, detail = _facility_view(rls_test_role, facility, account)
    # Only the facility's manageable accounts are listed and counted.
    assert listed == {admin_user.pk: False, staff_user.pk: False, account.pk: True}
    assert detail is True

    with as_rls_role(rls_test_role, facility_id=facility.pk) as cursor:
        cursor.execute("SELECT set_config('app.is_super_admin', '', false)")
        unlock(account, admin_user)
    listed, detail = _facility_view(rls_test_role, facility, account)
    assert listed[account.pk] is False
    assert detail is False


def test_the_list_decides_on_its_listed_accounts_only(
    facility,
    admin_user,
    staff_user,
    second_facility_user,
    rls_test_role,  # noqa: F811
):
    """The read bypass of the list covers the accounts it lists, not the facility's system accounts nor others."""
    hidden = User.objects.create_user(username="private-hidden-name", role=User.Role.SUPER_ADMIN, facility=facility)
    _failures(hidden, LOCKOUT_THRESHOLD, None)
    _failures(second_facility_user, LOCKOUT_THRESHOLD, second_facility_user.facility)

    with (
        patch.object(login_lockout, "_locked_among", wraps=login_lockout._locked_among) as decided,
        as_rls_role(rls_test_role, facility_id=facility.pk) as cursor,
    ):
        cursor.execute("SELECT set_config('app.is_super_admin', '', false)")
        rows = list_user_access(facility)

    assert sorted(row.user.pk for row in rows) == sorted([admin_user.pk, staff_user.pk])
    (call,) = decided.call_args_list
    assert sorted(call.args[0]) == sorted([admin_user.pk, staff_user.pk])


def test_both_audit_reads_of_the_lock_decision_are_bound_to_the_given_accounts(
    facility, staff_user, second_facility_user
):
    """The unlock read and the failure read each name the accounts asked for; neither reads another account."""
    _failures(second_facility_user, LOCKOUT_THRESHOLD, second_facility_user.facility)
    unlock(second_facility_user, second_facility_user)
    _failures(second_facility_user, LOCKOUT_THRESHOLD, second_facility_user.facility)

    with CaptureQueriesContext(connection) as queries:
        assert login_lockout._locked_among([staff_user.pk]) == set()

    reads = [query["sql"] for query in queries.captured_queries if 'FROM "core_auditlog"' in query["sql"]]
    assert len(reads) == 2
    for sql in reads:
        assert f'"core_auditlog"."user_id" IN ({staff_user.pk})' in sql
    assert login_lockout._locked_among([staff_user.pk, second_facility_user.pk]) == {second_facility_user.pk}
