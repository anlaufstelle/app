"""A device sends an entry while its account moves to another facility (Refs #3361).

Both sides run on a PostgreSQL connection of their own. The move is the change
form of the administration, so the order of its locks is the real one: the
account, then the facility rows. A request reads the facility of the account
once. The comparison with the stated facility and the write therefore see the
same facility, and a task that was accepted never lands in the other one.
"""

import pytest
from django.test import Client as HttpClient
from django.urls import reverse

from core.models import User, WorkItem
from core.views._offline_replay import OFFLINE_REPLAY_RESULT_HEADER, OFFLINE_REPLAY_RESULT_SAVED
from tests._lock_cycle_helpers import Session, run_sessions
from tests.offline.test_offline_facility_change import places_of_the_task, signed_in, transfer_task
from tests.test_admin_audit_completeness import form_data
from tests.test_admin_deletion_lock_cycles import _is_update_of

pytestmark = [pytest.mark.postgres, pytest.mark.django_db(transaction=True)]

_account_is_updated = _is_update_of("core_user")


def _account_is_read(sql, params):
    return sql.startswith("SELECT") and ' FROM "core_user"' in sql


def _task_is_stored(sql, params):
    return sql.startswith(f'INSERT INTO "{WorkItem._meta.db_table}"')


@pytest.fixture(params=[None, User.Role.LEAD], ids=["same role", "another role"])
def move(request, super_admin_user, staff_user, second_facility):
    """The submitted change form of the administration, opened before the race."""
    administration = HttpClient(raise_request_exception=False)
    administration.force_login(super_admin_user)
    session = administration.session
    session["mfa_verified"] = True
    session.save()
    path = reverse("admin:core_user_change", args=[staff_user.pk])
    data = form_data(administration.get(path)) | {"facility": str(second_facility.pk)}
    if request.param:
        data["role"] = request.param
    data = {name: value for name, value in data.items() if value is not False}
    return lambda: administration.post(path, data).status_code


@pytest.fixture
def transfer(staff_user, facility):
    staff_user.ensure_offline_key_salt()
    browser = signed_in(staff_user)
    browser.raise_request_exception = False

    def send():
        response = transfer_task(browser, origin=facility)
        return response.status_code, response.headers.get(OFFLINE_REPLAY_RESULT_HEADER)

    return send


def assert_stored_in_the_old_facility(results, staff_user, facility, second_facility):
    assert results == {"transfer": (200, OFFLINE_REPLAY_RESULT_SAVED), "move": 302}
    assert places_of_the_task() == [facility]
    staff_user.refresh_from_db()
    assert staff_user.facility == second_facility
    assert staff_user.offline_key_salt == ""


@pytest.mark.parametrize("park_after", [_account_is_read, _task_is_stored], ids=["account read", "task stored"])
def test_the_move_begins_during_the_transfer(park_after, transfer, move, staff_user, facility, second_facility):
    results = run_sessions(Session("transfer", transfer, park_after=park_after), Session("move", move))

    assert_stored_in_the_old_facility(results, staff_user, facility, second_facility)


def test_the_transfer_begins_before_the_move_is_committed(transfer, move, staff_user, facility, second_facility):
    results = run_sessions(Session("move", move, park_after=_account_is_updated), Session("transfer", transfer))

    assert_stored_in_the_old_facility(results, staff_user, facility, second_facility)
