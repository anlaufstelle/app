"""Pending deletion requests are bounded without changing list visibility."""

from uuid import uuid4

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import DeletionRequest

pytestmark = pytest.mark.django_db


def test_pending_request_list_is_page_scoped_but_keeps_total_and_history(client, staff_user, lead_user, monkeypatch):
    from core.views.event_deletion import DeletionRequestListView

    monkeypatch.setattr(DeletionRequestListView, "page_size", 2, raising=False)
    pending = [
        DeletionRequest.objects.create(
            facility=staff_user.facility,
            target_type=DeletionRequest.TargetType.CLIENT,
            target_id=uuid4(),
            requested_by=staff_user,
            reason=f"Antrag {index}",
        )
        for index in range(3)
    ]
    history = DeletionRequest.objects.create(
        facility=staff_user.facility,
        target_type=DeletionRequest.TargetType.CLIENT,
        target_id=uuid4(),
        requested_by=staff_user,
        reason="Früherer Antrag",
        reviewed_by=lead_user,
        reviewed_at=timezone.now(),
        status=DeletionRequest.Status.REJECTED,
    )
    client.force_login(lead_user)
    first = client.get(reverse("core:deletion_request_list"))
    second = client.get(reverse("core:deletion_request_list"), {"page": "2"})
    assert len(first.context["pending_requests"]) == 2
    assert len(second.context["pending_requests"]) == 1
    assert first.context["pending_page"].paginator.count == 3
    assert {dr.pk for dr in first.context["pending_requests"]} | {
        dr.pk for dr in second.context["pending_requests"]
    } == {dr.pk for dr in pending}
    assert list(first.context["rejected_requests"]) == [history]
    body = first.content.decode()
    assert "data-list-bulk-region" in body and "data-list-bulk-item" in body
    assert f'value="{second.context["pending_requests"][0].pk}"' not in body
