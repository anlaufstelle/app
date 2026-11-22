"""Personalized deletion request lists keep the existing own-request boundary."""

import uuid
from urllib.parse import parse_qs

import pytest
from django.urls import reverse

from core.models import DeletionRequest

pytestmark = pytest.mark.django_db


def test_status_and_view_link_keep_the_own_request_scope(client, facility, staff_user, lead_user):
    own = DeletionRequest.objects.create(
        facility=facility,
        target_type=DeletionRequest.TargetType.CLIENT,
        target_id=uuid.uuid4(),
        requested_by=staff_user,
        reason="Own pending request",
    )
    DeletionRequest.objects.create(
        facility=facility,
        target_type=DeletionRequest.TargetType.EVENT,
        target_id=uuid.uuid4(),
        requested_by=lead_user,
        reason="Another pending request",
    )

    client.force_login(staff_user)
    response = client.get(reverse("core:deletion_request_list"), {"status": "pending"})
    assert response.status_code == 200
    assert list(response.context["pending_requests"]) == [own]
    assert response.context["saved_filter_ui"]["kind"] == "deletion_requests"
    assert b"Another pending request" not in response.content
    assert client.get(reverse("core:list_columns", kwargs={"list_kind": "deletion_requests"})).status_code == 200

    response = client.get(reverse("core:deletion_request_list"), {"target_type": "Event"})
    assert not response.context["pending_requests"]
    response = client.get(reverse("core:deletion_request_list"), {"q": lead_user.username})
    assert not response.context["pending_requests"]

    client.force_login(lead_user)
    response = client.get(reverse("core:deletion_request_list"), {"q": lead_user.username})
    assert len(response.context["pending_requests"]) == 1


@pytest.mark.usefixtures("_encryption_key")
def test_named_view_roundtrip_keeps_filter_and_only_selected_card_metadata(client, admin_user):
    route = reverse("core:deletion_request_list")
    column = "own:base:created_at"
    kind = {"list_kind": "deletion_requests"}
    DeletionRequest.objects.create(
        facility=admin_user.facility,
        target_type=DeletionRequest.TargetType.CLIENT,
        target_id=uuid.uuid4(),
        requested_by=admin_user,
        reason="Reason to hide",
    )
    client.force_login(admin_user)
    config = client.post(
        reverse("core:list_columns", kwargs=kind),
        {"operation": "save", "columns": [column], "revision": 0, "layout_present": "1"},
    )
    assert config.status_code == 302
    create = reverse("core:saved_filter_create", kwargs=kind)
    response = client.post(
        f"{create}?definition_kind=view&status=pending",
        {"operation": "create", "name": "Pending with dates"},
        follow=True,
    )
    assert response.status_code == 200
    view = response.context["saved_filter_ui"]["selected"]
    assert view.is_view
    response = client.get(reverse("core:saved_filter_load", kwargs={**kind, "pk": view.pk}), follow=True)
    assert response.request["PATH_INFO"] == route
    assert parse_qs(response.request["QUERY_STRING"])["status"] == ["pending"]
    assert [entry["key"] for entry in response.context["list_columns"]["columns"]] == [column]
    assert b"Reason to hide" not in response.content
