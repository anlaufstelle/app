from datetime import UTC, date, datetime

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone

from core.models import KnowledgeArticle
from core.services.knowledge import save_article
from core.services.saved_list_filters import make_definition, restore_definition

pytestmark = pytest.mark.django_db


def test_editorial_period_uses_local_days_and_keeps_other_conditions(client, facility, lead_user, monkeypatch):
    today = date(2026, 11, 20)
    monkeypatch.setattr(timezone, "localdate", lambda *args, **kwargs: today)
    values = {"artikel-kategorie": "ablaeufe", "artikel-inhalt": "Text"}

    def article(title, changed_at):
        item = save_article(facility, lead_user, {**values, "artikel-titel": title})
        item.revisions.update(created_at=changed_at)
        return item

    current = article("Neue Anleitung", datetime(2026, 11, 19, 23, tzinfo=UTC))
    older = article("Alte Anleitung", datetime(2026, 10, 31, 22, 59, tzinfo=UTC))
    archived = article("Archivierte Anleitung", datetime(2026, 10, 1, tzinfo=UTC))
    KnowledgeArticle.objects.for_facility(facility).filter(pk=archived.pk).update(
        archived_at=datetime(2026, 11, 20, 22, 59, tzinfo=UTC)
    )
    client.force_login(lead_user)
    url = reverse("core:knowledge_editorial")
    with timezone.override("Europe/Berlin"):
        result = client.get(url, {"range": "today", "status": "draft", "q": "Anleitung"})
        assert list(result.context["page"]) == [current]
        assert b'data-period="today"' in result.content
        chip = next(item for item in result.context["active_filters"] if item["key"] == "period")
        assert set(client.get(chip["remove_url"]).context["page"]) == {current, older}
        assert dict(result.context["list_search_param_pairs"]) == {"range": "today", "status": "draft"}
        assert set(client.get(url, {"date_from": today, "date_to": today}).context["page"]) == {current, archived}
        assert list(client.get(url, {"range": "last_month", "status": "draft"}).context["page"]) == [older]


def test_editorial_saved_periods_are_relative_and_reject_lost_dates(facility, lead_user):
    definition = make_definition("knowledge", {"range": "today"}, facility, lead_user)
    assert definition["params"] == {"range": "today"}
    state, valid = restore_definition(definition, "knowledge", facility, lead_user, today=date(2026, 11, 21))
    assert valid and state["date_from"] == state["date_to"] == "2026-11-21"
    with pytest.raises(ValidationError):
        make_definition("knowledge", {"date_from": "2026-11-21", "date_to": "2026-11-20"}, facility, lead_user)
