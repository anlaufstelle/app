"""A shift with handover notes stays when somebody deletes it (Refs #3344).

``ShiftHandoverNote.time_filter`` protects the shift. Every way to delete one
in the browser has to say so, name the deactivation as the way out, and leave
shift, notes and audit log as they were, also for a note that is saved while
the deletion is under way.
"""

from datetime import time

import pytest
from django.contrib import messages as message_levels
from django.contrib.admin.helpers import ACTION_CHECKBOX_NAME
from django.db import connection
from django.urls import reverse
from django.utils import timezone

from core.models import AuditLog, ShiftHandoverNote, TimeFilter
from tests._field_deletion_helpers import PROOF_FIELD as _PROOF_FIELD
from tests._field_deletion_helpers import listing_proof as _proof
from tests._field_deletion_helpers import logged_deletions as _logged_deletions
from tests._field_deletion_helpers import response_notices as _notices
from tests._lock_cycle_helpers import Session, run_in_another_session, run_sessions
from tests.test_config_deletion_race import _answer, _signed_in

REASON = "Übergabenotizen"
WAY_OUT = "Deaktivieren Sie"
ROUTES = ["configuration", "admin-single", "admin-bulk"]


def _shift(facility, label="Night"):
    return TimeFilter.objects.create(facility=facility, label=label, start_time=time(22), end_time=time(6))


def _add_note(window):
    now = timezone.now()
    return ShiftHandoverNote.objects.create(
        facility_id=window.facility_id,
        shift_date=timezone.localdate(),
        time_filter=window,
        window_start=now,
        window_end=now,
        editable_until=now,
    )


def _prepare(client, route, *windows):
    """Open the confirmation as a browser does; return the address and the form of the confirming request."""
    if route == "configuration":
        path = reverse("core:config_time_filter_delete", args=[windows[0].pk])
        assert client.get(path).status_code == 200
        return path, {}
    if route == "admin-single":
        path = reverse("admin:core_timefilter_delete", args=[windows[0].pk])
        client.get(path, follow=True)
        return path, {"post": "yes"}
    path = reverse("admin:core_timefilter_changelist")
    data = {"action": "delete_selected", ACTION_CHECKBOX_NAME: [str(window.pk) for window in windows]}
    page = client.post(path, data)
    return path, {**data, "post": "yes", _PROOF_FIELD: _proof(page) or ""}


def _assert_kept_without_trace(window):
    assert TimeFilter.objects.filter(pk=window.pk).exists()
    assert ShiftHandoverNote.objects.filter(time_filter=window).count() == 1
    assert _logged_deletions(window.pk) == []
    assert not AuditLog.objects.filter(action=AuditLog.Action.CONFIG_DELETE).exists()


@pytest.mark.django_db
@pytest.mark.parametrize("route", ["configuration", "admin-single"])
def test_shift_with_notes_is_kept_and_the_deactivation_is_named(facility, admin_user, route):
    window = _shift(facility)
    _add_note(window)
    browser = _signed_in(admin_user)

    path, data = _prepare(browser, route, window)
    response = browser.post(path, data)

    assert response.status_code == 302
    assert [level for level, _text in _notices(response)] == [message_levels.ERROR]
    page = browser.get(response.url).content.decode()
    assert REASON in page and WAY_OUT in page
    _assert_kept_without_trace(window)


@pytest.mark.django_db
@pytest.mark.parametrize("route", ROUTES)
def test_notes_of_another_shift_do_not_keep_it(facility, admin_user, route):
    window, used = _shift(facility), _shift(facility, "Day")
    _add_note(used)
    browser = _signed_in(admin_user)

    path, data = _prepare(browser, route, window)
    response = browser.post(path, data)

    assert response.status_code == 302
    assert [level for level, _text in _notices(response)] == [message_levels.SUCCESS]
    assert not TimeFilter.objects.filter(pk=window.pk).exists()
    assert AuditLog.objects.filter(action=AuditLog.Action.CONFIG_DELETE, target_id=str(window.pk)).count() == 1
    assert ShiftHandoverNote.objects.filter(time_filter=used).count() == 1


@pytest.mark.django_db
def test_bulk_deletion_of_a_used_shift_offers_no_confirmation(facility, admin_user):
    window = _shift(facility)
    _add_note(window)
    data = {"action": "delete_selected", ACTION_CHECKBOX_NAME: [str(window.pk)]}

    page = _signed_in(admin_user).post(reverse("admin:core_timefilter_changelist"), data)

    assert page.status_code == 200
    assert REASON in page.content.decode() and WAY_OUT in page.content.decode()
    assert _proof(page) is None
    _assert_kept_without_trace(window)


@pytest.mark.django_db
def test_bulk_deletion_passes_over_the_used_shift(facility, admin_user):
    """The confirmation page names the shift that stays and lists only the other one, which goes."""
    unused, used = _shift(facility, "Day"), _shift(facility)
    _add_note(used)
    browser = _signed_in(admin_user)

    path, data = _prepare(browser, "admin-bulk", unused, used)
    page = browser.post(path, {key: value for key, value in data.items() if key not in ("post", _PROOF_FIELD)})
    response = browser.post(path, data)

    assert WAY_OUT in page.content.decode()
    assert response.status_code == 302
    notices = _notices(response)
    assert {level for level, _text in notices} == {message_levels.ERROR, message_levels.SUCCESS}
    assert [used.label in text and WAY_OUT in text for level, text in notices if level == message_levels.ERROR] == [
        True
    ]
    assert not TimeFilter.objects.filter(pk=unused.pk).exists()
    assert TimeFilter.objects.filter(pk=used.pk).exists()
    assert ShiftHandoverNote.objects.filter(time_filter=used).count() == 1
    deletions = AuditLog.objects.filter(action=AuditLog.Action.CONFIG_DELETE)
    assert list(deletions.values_list("target_id", flat=True)) == [str(unused.pk)]


@pytest.mark.postgres
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("route", ROUTES)
def test_note_saved_after_the_confirmation_keeps_the_shift(facility, admin_user, route):
    """The note commits right before the deletion locks the shift."""
    window = _shift(facility)
    browser = _signed_in(admin_user)
    path, data = _prepare(browser, route, window)
    saved = []

    def save_before_the_lock(execute, sql, params, many, context):
        if not saved and ("pg_advisory_xact_lock(2525" in sql or ("core_timefilter" in sql and "FOR " in sql)):
            saved.append(run_in_another_session(lambda: _add_note(window) and "saved"))
        return execute(sql, params, many, context)

    def delete():
        with connection.execute_wrapper(save_before_the_lock):
            return _answer(browser.post(path, data))

    results = run_sessions(Session("deletion", delete))

    assert saved == ["saved"]
    status, _location, notices = results["deletion"]
    assert status == 302
    assert [level for level, _text in notices] == [message_levels.ERROR]
    assert REASON in notices[0][1] and WAY_OUT in notices[0][1]
    _assert_kept_without_trace(window)
