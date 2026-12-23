"""An account created in the repeated hour of the clock change stays editable in the Django admin (Refs #3359).

On the last Sunday of October the hour from two to three o'clock comes twice.
The page shows the moment an account was created in local time, and the field
refuses such a time as ambiguous, also when nobody touched it. The account
could neither be changed nor deactivated there.
"""

import re
from datetime import UTC, datetime
from html import unescape

import pytest
from django.urls import reverse

from core.models import AuditLog, User
from tests.test_admin_audit_completeness import form_data

pytestmark = pytest.mark.django_db

A = AuditLog.Action

# Both are 02:30:15 on the page, first in summer time and an hour later in winter time.
FIRST_HOUR = datetime(2026, 10, 25, 0, 30, 15, 678901, tzinfo=UTC)
SECOND_HOUR = FIRST_HOUR.replace(hour=1)
ORDINARY = datetime(2026, 1, 2, 3, 4, 5, 678901, tzinfo=UTC)

both_hours = pytest.mark.parametrize("moment", [FIRST_HOUR, SECOND_HOUR], ids=["first hour", "second hour"])


@pytest.fixture
def system_browser(client, super_admin_user):
    client.force_login(super_admin_user)
    return client


@pytest.fixture
def path(staff_user):
    return reverse("admin:core_user_change", args=[staff_user.pk])


def _created(account, moment):
    User.objects.filter(pk=account.pk).update(date_joined=moment)


def _entries(account):
    entries = AuditLog.objects.filter(target_type="User", target_id=str(account.pk)).exclude(action=A.SYSTEM_VIEW)
    return list(entries.values_list("action", "detail__changed_fields"))


def _sent_again(response):
    """What the browser sends for the page as it was answered; the moment is read from the HTML."""
    request = response.wsgi_request
    data = request.POST.dict() if request.method == "POST" else form_data(response)
    tags = re.findall(r"<input[^>]*date_joined[^>]*>", response.content.decode())
    inputs = [dict(re.findall(r'([\w-]+)="([^"]*)"', tag)) for tag in tags]
    moment = {tag["name"]: unescape(tag["value"]) for tag in inputs}
    assert set(moment) == {name for name in data if "date_joined" in name}
    return data | moment


@both_hours
def test_the_untouched_moment_does_not_keep_the_form_from_saving(system_browser, staff_user, path, moment):
    _created(staff_user, moment)
    data = _sent_again(system_browser.get(path))
    assert (data["date_joined_0"], data["date_joined_1"]) == ("25.10.2026", "02:30:15")

    response = system_browser.post(path, data | {"email": "updated@example.test"})

    assert response.status_code == 302, response.context["adminform"].form.errors
    staff_user.refresh_from_db()
    assert (staff_user.email, staff_user.date_joined) == ("updated@example.test", moment)
    assert _entries(staff_user) == [(A.CONFIG_UPDATE, ["email"])]


@both_hours
def test_the_account_can_be_deactivated(system_browser, staff_user, path, moment):
    _created(staff_user, moment)
    data = _sent_again(system_browser.get(path))
    del data["is_active"]

    response = system_browser.post(path, data)

    assert response.status_code == 302, response.context["adminform"].form.errors
    staff_user.refresh_from_db()
    assert (staff_user.is_active, staff_user.date_joined) == (False, moment)
    assert [action for action, _fields in _entries(staff_user)] == [A.USER_DEACTIVATED]


@both_hours
def test_a_refused_page_can_be_corrected(system_browser, staff_user, path, moment):
    """The answer names the actual error alone, and the moment stays untouched when the page is sent again."""
    _created(staff_user, moment)
    refused = system_browser.post(path, _sent_again(system_browser.get(path)) | {"email": "no address"})
    assert set(refused.context["adminform"].form.errors) == {"email"}

    response = system_browser.post(path, _sent_again(refused) | {"email": "updated@example.test"})

    assert response.status_code == 302, response.context["adminform"].form.errors
    staff_user.refresh_from_db()
    assert (staff_user.email, staff_user.date_joined) == ("updated@example.test", moment)


def test_an_outdated_page_is_refused_for_that_reason_alone(system_browser, staff_user, path):
    _created(staff_user, SECOND_HOUR)
    data = _sent_again(system_browser.get(path))
    User.objects.filter(pk=staff_user.pk).update(email="other@example.test")

    response = system_browser.post(path, data | {"email": "updated@example.test"})

    assert set(response.context["adminform"].form.errors) == {"__all__"}
    staff_user.refresh_from_db()
    assert (staff_user.email, staff_user.date_joined) == ("other@example.test", SECOND_HOUR)


@pytest.mark.parametrize("stored", [ORDINARY, SECOND_HOUR], ids=["ordinary", "second hour"])
def test_a_new_ambiguous_moment_is_refused_however_often_it_is_sent(system_browser, staff_user, path, stored):
    _created(staff_user, stored)
    page = system_browser.get(path)
    typed = {"date_joined_0": "25.10.2026", "date_joined_1": "02:45:00", "email": "updated@example.test"}

    for _attempt in range(2):
        page = system_browser.post(path, _sent_again(page) | typed)

        assert page.status_code == 200
        [error] = page.context["adminform"].form.errors.as_data()["date_joined"]
        assert error.code == "ambiguous_timezone"
    staff_user.refresh_from_db()
    assert staff_user.date_joined == stored
    assert staff_user.email != "updated@example.test"
    assert _entries(staff_user) == []


def test_a_new_clear_moment_replaces_an_ambiguous_one(system_browser, staff_user, path):
    _created(staff_user, SECOND_HOUR)
    data = _sent_again(system_browser.get(path))

    response = system_browser.post(path, data | {"date_joined_1": "04:00:00"})

    assert response.status_code == 302, response.context["adminform"].form.errors
    staff_user.refresh_from_db()
    assert staff_user.date_joined == datetime(2026, 10, 25, 3, 0, tzinfo=UTC)
    assert _entries(staff_user) == [(A.CONFIG_UPDATE, ["date_joined"])]


def test_a_new_moment_survives_the_correction_of_another_field(system_browser, staff_user, path):
    """The refused page showed the new moment, and the second submission dropped it without a word."""
    _created(staff_user, ORDINARY)
    entered = {"date_joined_1": "05:06:07", "email": "no address"}
    refused = system_browser.post(path, _sent_again(system_browser.get(path)) | entered)
    assert set(refused.context["adminform"].form.errors) == {"email"}

    response = system_browser.post(path, _sent_again(refused) | {"email": "updated@example.test"})

    assert response.status_code == 302, response.context["adminform"].form.errors
    staff_user.refresh_from_db()
    assert staff_user.date_joined == datetime(2026, 1, 2, 4, 6, 7, tzinfo=UTC)
    [(action, fields)] = _entries(staff_user)
    assert (action, set(fields)) == (A.CONFIG_UPDATE, {"date_joined", "email"})
