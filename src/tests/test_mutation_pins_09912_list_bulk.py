"""Pins for facility scope, selection lifetime and case assignment of bulk actions.

Source: surviving variants of the release-0.99.12 checkpoint in
``core.services.list_bulk_actions`` (Refs #3100).
"""

from types import SimpleNamespace

import pytest
from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.utils import translation

from core.models import AuditLog, DeletionRequest, User
from core.services.list_bulk_actions import perform_bulk_action, prepare_bulk_action, review_bulk_action
from tests.test_list_bulk_actions import request_for, selection

pytestmark = pytest.mark.django_db

SELECTION_EXPIRED = "Die Auswahl ist ungültig oder abgelaufen. Bitte erneut auswählen."
NO_AVAILABLE_ASSIGNEE = "Bitte eine verfügbare Fachkraft auswählen."
NOTHING_CHANGED = "Bereits erledigt; nichts geändert."
# A whole second keeps the signed timestamp identical to the controlled clock.
SIGNED_AT = 1_900_000_000.0


@pytest.mark.parametrize("current", ["missing", "foreign"])
def test_preview_requires_the_users_own_current_facility(staff_user, client_identified, other_facility, current):
    """x__authorize__mutmut_2."""
    request = SimpleNamespace(user=staff_user, current_facility=None if current == "missing" else other_facility)

    with pytest.raises(PermissionDenied):
        prepare_bulk_action(request, "clients", "request_delete", [str(client_identified.pk)])


@pytest.fixture
def signing_clock(monkeypatch):
    clock = SimpleNamespace(now=SIGNED_AT)
    monkeypatch.setattr(signing, "time", SimpleNamespace(time=lambda: clock.now))
    return clock


def test_selection_is_valid_for_exactly_fifteen_minutes(staff_user, client_identified, signing_clock):
    """x__payload__mutmut_4, _7, _8."""
    token = selection(staff_user, "clients", "request_delete", [client_identified])["token"]

    signing_clock.now = SIGNED_AT + 900
    reviewed = review_bulk_action(request_for(staff_user), token)["token"]
    # The preview hands back the reviewed token; a newly signed one would extend the lifetime.
    assert reviewed == token

    signing_clock.now = SIGNED_AT + 901
    for step in (
        lambda: review_bulk_action(request_for(staff_user), reviewed),
        lambda: perform_bulk_action(request_for(staff_user), reviewed, reason="Bitte löschen"),
    ):
        with translation.override("de"), pytest.raises(ValidationError) as expired:
            step()
        assert expired.value.messages == [SELECTION_EXPIRED]
    assert not DeletionRequest.objects.exists()


def _user(facility, username, role, *, is_active=True):
    return User.objects.create_user(username=username, role=role, facility=facility, is_active=is_active)


@pytest.mark.parametrize("candidate", ["other_facility", "inactive", "assistant"])
def test_assignment_rejects_unavailable_professionals_before_any_row(
    staff_user, lead_user, case_open, other_facility, candidate
):
    """x_perform_bulk_action__mutmut_48-50, _54-58."""
    assignee = {
        "other_facility": lambda: _user(other_facility, "foreign-staff", User.Role.STAFF),
        "inactive": lambda: _user(staff_user.facility, "inactive-staff", User.Role.STAFF, is_active=False),
        "assistant": lambda: _user(staff_user.facility, "assistant-two", User.Role.ASSISTANT),
    }[candidate]()
    token = selection(staff_user, "cases", "assign", [case_open])["token"]
    audits = AuditLog.objects.count()

    with translation.override("de"), pytest.raises(ValidationError) as refused:
        perform_bulk_action(request_for(staff_user), token, assignee_id=str(assignee.pk))

    assert refused.value.messages == [NO_AVAILABLE_ASSIGNEE]
    case_open.refresh_from_db()
    assert case_open.lead_user_id is None
    assert AuditLog.objects.count() == audits

    result = perform_bulk_action(request_for(staff_user), token, assignee_id=str(lead_user.pk))
    case_open.refresh_from_db()
    assert result[0]["status"] == "done"
    assert case_open.lead_user_id == lead_user.pk


def test_assignment_without_assignee_argument_is_refused(staff_user, lead_user, case_open):
    """x_perform_bulk_action__mutmut_2: a missing choice no longer clears the lead (Refs #3356)."""
    case_open.lead_user = lead_user
    case_open.save(update_fields=["lead_user"])
    token = selection(staff_user, "cases", "assign", [case_open])["token"]

    with translation.override("de"), pytest.raises(ValidationError) as refused:
        perform_bulk_action(request_for(staff_user), token)

    assert refused.value.messages == ["Bitte eine Fachkraft oder „Niemand“ auswählen."]
    case_open.refresh_from_db()
    assert case_open.lead_user_id == lead_user.pk


def test_reassigning_the_same_lead_is_skipped_without_audit(staff_user, lead_user, case_open):
    """x__perform__mutmut_37, x_perform_bulk_action__mutmut_212 and _218-220 report a change or alter the message."""
    first = selection(staff_user, "cases", "assign", [case_open])["token"]
    assert perform_bulk_action(request_for(staff_user), first, assignee_id=str(lead_user.pk))[0]["status"] == "done"
    audits = AuditLog.objects.count()

    again = selection(staff_user, "cases", "assign", [case_open])["token"]
    result = perform_bulk_action(request_for(staff_user), again, assignee_id=str(lead_user.pk))

    case_open.refresh_from_db()
    assert (result[0]["status"], result[0]["message"]) == ("skipped", NOTHING_CHANGED)
    assert case_open.lead_user_id == lead_user.pk
    assert AuditLog.objects.count() == audits
