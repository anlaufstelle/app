"""The bulk deletion of the administration when no chosen row is left (Refs #3356).

Somebody else can delete the chosen rows after the list was opened. The
confirmation page then has nothing to list and offers no confirmation.
"""

from datetime import time

import pytest
from django.contrib import messages as message_levels
from django.contrib.admin.helpers import ACTION_CHECKBOX_NAME
from django.contrib.messages import get_messages
from django.urls import reverse

from core.models import AuditLog, TimeFilter
from tests.test_config_deletion_race import _signed_in

NOTHING = "Keines der ausgewählten Objekte lässt sich löschen."
CONFIRM = 'name="post"'

pytestmark = pytest.mark.django_db


@pytest.fixture
def shift(facility):
    return TimeFilter.objects.create(facility=facility, label="Night", start_time=time(22), end_time=time(6))


def _choose(admin_user, *pks, **data):
    path = reverse("admin:core_timefilter_changelist")
    chosen = {"action": "delete_selected", ACTION_CHECKBOX_NAME: [str(pk) for pk in pks]}
    return _signed_in(admin_user).post(path, chosen | data)


def _assert_nothing_deleted(shift):
    assert TimeFilter.objects.filter(pk=shift.pk).exists()
    assert not AuditLog.objects.filter(action=AuditLog.Action.CONFIG_DELETE).exists()


def test_rows_that_are_gone_leave_a_notice_without_a_confirmation(facility, admin_user, shift):
    gone = TimeFilter.objects.create(facility=facility, label="Gone", start_time=time(6), end_time=time(14))
    gone_pk = gone.pk
    gone.delete()

    page = _choose(admin_user, gone_pk)

    assert page.status_code == 200
    assert (page.context["nothing_to_delete"], page.context["kept_rows"]) == (True, [])
    body = page.content.decode()
    assert NOTHING in body
    assert CONFIRM not in body
    assert f'href="{reverse("admin:core_timefilter_changelist")}"' in body
    _assert_nothing_deleted(shift)


def test_one_row_that_is_left_is_offered_for_confirmation(admin_user, shift):
    """The counterpart: with a row to delete the page has no such notice."""
    page = _choose(admin_user, shift.pk)

    assert page.status_code == 200
    assert page.context["nothing_to_delete"] is False
    body = page.content.decode()
    assert NOTHING not in body
    assert CONFIRM in body
    _assert_nothing_deleted(shift)


def test_without_any_chosen_row_the_list_asks_for_one(admin_user, shift):
    response = _choose(admin_user, index="0")  # the button of the list sends its position

    assert response.status_code == 302
    assert [message.level for message in get_messages(response.wsgi_request)] == [message_levels.WARNING]
    _assert_nothing_deleted(shift)
