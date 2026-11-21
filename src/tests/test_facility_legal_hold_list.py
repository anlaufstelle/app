from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import LegalHold, Settings
from core.retention.legal_holds import create_hold_for_target
from core.services.knowledge import save_article

pytestmark = pytest.mark.django_db


def test_overview_shows_active_facility_holds_and_orders_reviews(
    client, admin_user, lead_user, facility, second_facility, second_facility_user, client_identified, settings_obj
):
    today = timezone.localdate()
    Settings.objects.for_facility(facility).update(legal_hold_article_enabled=True)
    person = create_hold_for_target(
        facility, target_type="Client", target_id=client_identified.pk, user=lead_user, reason="Vorgang Person"
    )
    article = save_article(
        facility,
        admin_user,
        {"artikel-titel": "Geschützter Inhalt", "artikel-kategorie": "ablaeufe", "artikel-inhalt": "Vertraulich"},
    )
    yesterday = today - timedelta(days=1)
    with patch("core.retention.legal_holds.timezone.localdate", return_value=yesterday):
        review = create_hold_for_target(
            facility,
            target_type="KnowledgeArticle",
            target_id=article.pk,
            user=admin_user,
            reason="Vorgang Artikel",
            review_on=yesterday,
        )
    ongoing = LegalHold.objects.create(
        facility=facility, target_type="Activity", target_id=uuid4(), reason="Aktivität", created_by=admin_user
    )
    expired = LegalHold.objects.create(
        facility=facility,
        target_type="Event",
        target_id=uuid4(),
        reason="Abgelaufen",
        created_by=admin_user,
        expires_at=yesterday,
    )
    dismissed = LegalHold.objects.create(
        facility=facility,
        target_type="Case",
        target_id=uuid4(),
        reason="Aufgehoben",
        created_by=admin_user,
        dismissed_at=timezone.now(),
    )
    foreign = LegalHold.objects.create(
        facility=second_facility,
        target_type="Case",
        target_id=uuid4(),
        reason="Andere Einrichtung",
        created_by=second_facility_user,
    )

    client.force_login(lead_user)
    url = reverse("core:facility_legal_hold_list")
    assert client.get(url).status_code == 403
    client.force_login(admin_user)
    response = client.get(url, {"facility": second_facility.pk})
    assert [hold.pk for hold in response.context["page"]] == [review.pk, ongoing.pk, person.pk]
    assert reverse("core:knowledge_hold", args=[article.pk]).encode() in response.content
    assert reverse("core:client_legal_hold", args=[client_identified.pk]).encode() in response.content
    assert str(ongoing.target_id).encode() in response.content
    assert str(foreign.target_id).encode() not in response.content
    assert "Geschützter Inhalt".encode() not in response.content
    assert [h.pk for h in client.get(url, {"status": "expired"}).context["page"]] == [expired.pk]
    assert [h.pk for h in client.get(url, {"status": "dismissed"}).context["page"]] == [dismissed.pk]
    assert [h.pk for h in client.get(url, {"target_type": "Activity"}).context["page"]] == [ongoing.pk]
    assert client.post(url).status_code == 405


def test_overview_does_not_link_an_unavailable_target(client, facility, admin_user, sample_event):
    sample_event.is_deleted = True
    sample_event.save(update_fields=["is_deleted"])
    LegalHold.objects.create(
        facility=facility, target_type="Event", target_id=sample_event.pk, reason="Aufbewahrung", created_by=admin_user
    )
    client.force_login(admin_user)
    response = client.get(reverse("core:facility_legal_hold_list"))
    assert str(sample_event.pk).encode() in response.content
    assert reverse("core:event_legal_hold", args=[sample_event.pk]).encode() not in response.content
