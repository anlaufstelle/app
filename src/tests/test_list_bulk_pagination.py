"""Deletion requests are scoped to the selected status and page."""

import re
from html import unescape
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import DeletionRequest

pytestmark = pytest.mark.django_db


def test_pending_request_list_is_page_scoped_and_history_has_its_own_filter(client, staff_user, lead_user, monkeypatch):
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
    assert first.context["standard_table_page"].paginator.count == 3
    assert {dr.pk for dr in first.context["pending_requests"]} | {
        dr.pk for dr in second.context["pending_requests"]
    } == {dr.pk for dr in pending}
    assert not first.context["rejected_requests"]
    rejected = client.get(reverse("core:deletion_request_list"), {"status": "rejected"})
    assert list(rejected.context["rejected_requests"]) == [history]
    body = first.content.decode()
    assert "data-list-bulk-region" in body and "data-list-bulk-item" in body
    assert f'value="{second.context["pending_requests"][0].pk}"' not in body


def test_completed_requests_use_the_same_pagination_and_keep_query(client, staff_user, lead_user, monkeypatch):
    from core.views.event_deletion import DeletionRequestListView

    monkeypatch.setattr(DeletionRequestListView, "page_size", 2)
    for index in range(3):
        DeletionRequest.objects.create(
            facility=staff_user.facility,
            target_type=DeletionRequest.TargetType.CLIENT,
            target_id=uuid4(),
            requested_by=staff_user,
            reason=f"Verlauf {index}",
            reviewed_by=lead_user,
            reviewed_at=timezone.now(),
            status=DeletionRequest.Status.REJECTED,
        )
    url = reverse("core:deletion_request_list")
    client.force_login(lead_user)
    assert b"Verlauf" not in client.get(url).content

    filters = {"status": "rejected", "q": staff_user.username, "sort": "own:base:created_at"}
    first = client.get(url, filters)
    second = client.get(url, {**filters, "page": 2})

    assert [record.reason for record in first.context["rejected_requests"]] == ["Verlauf 0", "Verlauf 1"]
    assert [record.reason for record in second.context["rejected_requests"]] == ["Verlauf 2"]
    next_link = re.search(r'href="([^"]+)"\s+aria-label="Nächste Seite"', first.content.decode())
    assert next_link is not None
    assert parse_qs(urlsplit(unescape(next_link[1])).query) == {
        "page": ["2"],
        **{key: [value] for key, value in filters.items()},
    }
    assert b"data-list-bulk-region" not in first.content
