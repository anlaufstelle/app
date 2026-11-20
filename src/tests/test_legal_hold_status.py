from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import LegalHold, PersonalListColumns

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    ("target_type", "target_fixture", "route", "record_fixture", "role"),
    (
        ("Client", "client_identified", "client_detail", "client_identified", "assistant_user"),
        ("Event", "case_event", "client_detail", "client_identified", "assistant_user"),
        ("Case", "case_open", "case_detail", "case_open", "staff_user"),
        ("Client", "client_identified", "case_detail", "case_open", "staff_user"),
        ("Event", "case_event", "case_detail", "case_open", "staff_user"),
        ("Event", "case_event", "event_detail", "case_event", "assistant_user"),
        ("Client", "client_identified", "event_detail", "case_event", "assistant_user"),
        ("Case", "case_open", "event_detail", "case_event", "assistant_user"),
    ),
)
def test_details_show_the_effective_hold_to_readers(
    client, request, facility, admin_user, target_type, target_fixture, route, record_fixture, role
):
    record = request.getfixturevalue(record_fixture)
    target = request.getfixturevalue(target_fixture)
    client.force_login(request.getfixturevalue(role))
    url = reverse(f"core:{route}", args=[record.pk])
    marker = b'data-testid="legal-hold-status"'
    assert marker not in client.get(url).content

    hold = LegalHold.objects.create(
        facility=facility,
        target_type=target_type,
        target_id=target.pk,
        created_by=admin_user,
        reason="Private reason X7",
        expires_at=timezone.localdate(),
    )
    response = client.get(url)
    assert response.status_code == 200
    assert marker in response.content
    assert b"Aufbewahrungssperre (Legal Hold)" in response.content
    assert b"Private reason X7" not in response.content
    assert b"Legal Hold verwalten" not in response.content

    LegalHold.objects.filter(pk=hold.pk).update(expires_at=timezone.localdate() - timedelta(days=1))
    assert marker not in client.get(url).content
    LegalHold.objects.filter(pk=hold.pk).update(expires_at=None, dismissed_at=timezone.now())
    assert marker not in client.get(url).content


@pytest.mark.parametrize(("customized", "target_type"), ((False, "Case"), (True, "Event")))
def test_case_list_marks_effective_holds(
    client, facility, staff_user, admin_user, case_open, case_event, customized, target_type
):
    if customized:
        PersonalListColumns.objects.create(
            facility=facility, owner=staff_user, list_kind="cases", columns=["own:base:status"]
        )
    target = case_open if target_type == "Case" else case_event
    client.force_login(staff_user)
    url = reverse("core:case_list")
    assert b">Legal Hold</span>" not in client.get(url).content

    hold = LegalHold.objects.create(
        facility=facility,
        target_type=target_type,
        target_id=target.pk,
        reason="Private reason X7",
        created_by=admin_user,
        expires_at=timezone.localdate(),
    )
    response = client.get(url, HTTP_HX_REQUEST="true")
    assert response.status_code == 200
    assert b">Legal Hold</span>" in response.content
    assert b"Private reason X7" not in response.content
    assert b"Legal Hold verwalten" not in response.content

    LegalHold.objects.filter(pk=hold.pk).update(expires_at=timezone.localdate() - timedelta(days=1))
    assert b">Legal Hold</span>" not in client.get(url).content
