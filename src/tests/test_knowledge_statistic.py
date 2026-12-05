"""Article statistics count historical first publications across one filtered population."""

from collections import Counter
from datetime import UTC, date, datetime, timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from core.forms.knowledge import KnowledgeStatisticForm
from core.models import DocumentType, KnowledgeArticle, KnowledgeArticleRevision, Settings
from core.retention.legal_holds import create_hold_for_target
from core.services.dashboard.statistics import STATISTICS_MAX_CUSTOM_RANGE_DAYS
from core.services.knowledge import archive_article, save_article
from core.services.knowledge_schema import KNOWLEDGE_CATEGORY, assign_knowledge_core_fields
from core.services.knowledge_statistic import _build_trend

pytestmark = pytest.mark.django_db


def _publish(facility, editor, category, day, *, document_type=None, article=None):
    article = save_article(
        facility,
        editor,
        {"artikel-titel": "Anleitung", "artikel-kategorie": category, "artikel-inhalt": "Anrufen"},
        publish=True,
        article=article,
        document_type=document_type,
        expected_revision=article.latest_revision_id if article else None,
    )
    KnowledgeArticleRevision.objects.filter(pk=article.published_revision_id).update(published_at=day)
    return article


def test_first_publication_defines_every_statistic(client, facility, lead_user, foreign_knowledge_article):
    first_day = datetime(2025, 2, 28, 23, tzinfo=UTC)  # March 1 in Europe/Berlin.
    article = _publish(facility, lead_user, "checklisten", first_day)
    article = _publish(facility, lead_user, "ablaeufe", datetime(2025, 6, 1, tzinfo=UTC), article=article)
    archive_article(article, lead_user, expected_revision=article.latest_revision_id)
    other_type = DocumentType.objects.create(
        facility=facility, entity_type=DocumentType.EntityType.KNOWLEDGE, name="FAQ"
    )
    assign_knowledge_core_fields(other_type)
    _publish(facility, lead_user, "checklisten", first_day, document_type=other_type)
    _publish(facility, lead_user, "ablaeufe", first_day, document_type=article.document_type)
    save_article(
        facility, lead_user, {"artikel-titel": "Entwurf", "artikel-kategorie": "checklisten", "artikel-inhalt": "Text"}
    )
    KnowledgeArticleRevision.objects.filter(pk=foreign_knowledge_article.published_revision_id).update(
        published_at=first_day
    )

    category_field = facility.field_templates.get(slug=KNOWLEDGE_CATEGORY)
    for option in category_field.options_json:
        if option["slug"] == "checklisten":
            option["is_active"] = False
    category_field.save(update_fields=["options_json"])

    client.force_login(lead_user)
    url = reverse("core:knowledge_statistic")
    assert url == "/knowledge/statistic/"
    assert f'href="{url}"'.encode() in client.get(reverse("core:knowledge_editorial")).content
    query = {"period": "custom", "date_from": "2025-03-01", "date_to": "2025-03-02"}
    overview = client.get(url, query).context["statistic"]
    assert overview["total"] == 3
    assert sorted(count for _, count in overview["by_category"]) == [1, 2]
    assert sorted(count for _, count in overview["by_document_type"]) == [1, 2]
    assert overview["trend"] == [(date(2025, 3, 1), 3), (date(2025, 3, 2), 0)]

    filtered = client.get(url, {**query, "category": "checklisten", "document_type": article.document_type_id})
    statistic = filtered.context["statistic"]
    assert statistic["total"] == 1
    for key in ("by_category", "by_document_type", "trend"):
        assert sum(count for _, count in statistic[key]) == 1
    assert client.get(url, {**query, "document_type": other_type.pk}).context["statistic"]["total"] == 1
    assert (
        client.get(url, {**query, "date_from": "2025-06-01", "date_to": "2025-06-01"}).context["statistic"]["total"]
        == 0
    )


def test_article_statistic_range_and_access(client, facility, lead_user, assistant_user, foreign_knowledge_article):
    discarded = _publish(facility, lead_user, "checklisten", datetime(2020, 1, 1, tzinfo=UTC))
    KnowledgeArticle.objects.filter(pk=discarded.pk).update(deleted_at=timezone.now(), deleted_by=lead_user)
    article = _publish(facility, lead_user, "checklisten", datetime(2024, 12, 29, tzinfo=UTC))
    revision = article.published_revision
    revision.data_json.pop(KNOWLEDGE_CATEGORY)
    revision.save(update_fields=["data_json"])
    other = _publish(facility, lead_user, "checklisten", datetime(2025, 1, 6, tzinfo=UTC))
    revision = other.published_revision
    revision.data_json[KNOWLEDGE_CATEGORY] = "legacy-category"
    revision.save(update_fields=["data_json"])

    url = reverse("core:knowledge_statistic")
    assert client.get(url).status_code == 302
    client.force_login(assistant_user)
    assert client.get(url).status_code == 403
    client.force_login(lead_user)
    assert client.get(url).context["date_from"] == date(timezone.localdate().year, 1, 1)
    overview = client.get(url, {"period": "all", "category": ":uncategorized"}).context
    assert overview["date_from"] == date(2024, 12, 29)
    assert overview["statistic"]["total"] == 2
    assert len(overview["statistic"]["by_category"]) == 1

    custom = {"period": "custom", "date_from": "2024-12-29", "date_to": "2025-02-01"}
    trend = client.get(url, custom).context["statistic"]["trend"]
    assert trend[:4] == [
        (date(2024, 12, 23), 1),
        (date(2024, 12, 30), 0),
        (date(2025, 1, 6), 1),
        (date(2025, 1, 13), 0),
    ]
    for date_to in ("2024-12-28", "2030-01-01", "not-a-date", ""):
        invalid = client.get(url, {**custom, "date_to": date_to})
        assert invalid.context["form"].has_error("date_to")
        assert invalid.context["form"]["date_to"].value() == date_to
        assert invalid.context["statistic"] is None
        assert b'aria-invalid="true"' in invalid.content

    foreign_type = client.get(url, {"document_type": foreign_knowledge_article.document_type_id})
    assert foreign_type.context["form"].has_error("document_type")
    assert foreign_type.context["statistic"] is None


@pytest.mark.parametrize(
    ("period", "start"),
    (("", date(2025, 1, 1)), ("month", date(2025, 3, 1)), ("last_12_months", date(2024, 4, 1)), ("all", None)),
)
def test_statistic_period_presets(period, start):
    today = date(2025, 3, 21)
    form = KnowledgeStatisticForm({"period": period}, categories={}, document_types={})
    assert form.is_valid()
    assert form.dates(today) == (start, today)


@pytest.mark.parametrize(
    ("days", "expected_interval", "first_counts"),
    [
        (31, "day", (2, 3)),
        (32, "week", (5, 0)),
        (90, "week", (5, 0)),
        (91, "month", (5, 0)),
        (STATISTICS_MAX_CUSTOM_RANGE_DAYS + 1, "month", (5, 0)),
        (STATISTICS_MAX_CUSTOM_RANGE_DAYS + 2, "year", (5, 0)),
    ],
)
def test_trend_uses_inclusive_range_boundaries(days, expected_interval, first_counts):
    start = date(2024, 1, 1)
    counts = Counter({start: 2, start + timedelta(days=1): 3})

    interval, trend = _build_trend(counts, start, start + timedelta(days=days - 1))

    assert interval == expected_interval
    assert tuple(count for _, count in trend[:2]) == first_counts
    assert sum(count for _, count in trend) == 5


def test_statistic_long_ranges_and_empty_selection(client, facility, lead_user):
    _publish(facility, lead_user, "checklisten", datetime(2020, 12, 31, tzinfo=UTC))
    _publish(facility, lead_user, "checklisten", datetime(2022, 1, 1, tzinfo=UTC))
    client.force_login(lead_user)
    url = reverse("core:knowledge_statistic")
    statistic = client.get(url, {"period": "all"}).context["statistic"]
    assert statistic["interval"] == "year"
    assert statistic["trend"][:3] == [(date(2020, 1, 1), 1), (date(2021, 1, 1), 0), (date(2022, 1, 1), 1)]
    query = {"period": "custom", "date_from": "2021-11-01", "date_to": "2022-02-28"}
    statistic = client.get(url, query).context["statistic"]
    assert statistic["interval"] == "month"
    assert statistic["trend"] == [
        (date(2021, 11, 1), 0),
        (date(2021, 12, 1), 0),
        (date(2022, 1, 1), 1),
        (date(2022, 2, 1), 0),
    ]
    empty = client.get(url, {**query, "category": "ablaeufe"}).context["statistic"]
    assert empty["total"] == sum(count for _, count in empty["trend"]) == 0
    assert empty["trend_max"] == statistic["trend_max"] == 1


def test_held_article_disappears_from_statistics(client, facility, lead_user, admin_user, settings_obj):
    day = datetime(2025, 6, 1, tzinfo=UTC)
    held = _publish(facility, lead_user, "checklisten", datetime(2024, 10, 1, tzinfo=UTC))
    _publish(facility, lead_user, "ablaeufe", day)
    Settings.objects.for_facility(facility).update(legal_hold_article_enabled=True)
    hold = create_hold_for_target(
        facility,
        target_type="KnowledgeArticle",
        target_id=held.pk,
        user=admin_user,
        reason="AZ 12",
        review_on=timezone.localdate(),
    )
    client.force_login(lead_user)
    url = reverse("core:knowledge_statistic")
    query = {"period": "all"}
    statistic = client.get(url, query).context["statistic"]
    assert statistic["total"] == sum(count for _, count in statistic["trend"]) == 1
    assert statistic["date_from"] == day.date()
    assert client.get(url, {**query, "category": "checklisten"}).context["statistic"]["total"] == 0

    client.force_login(admin_user)
    release = reverse("core:knowledge_hold_dismiss", args=[held.pk, hold.pk])
    assert client.post(release, {"reason": "Verfahren abgeschlossen"}).status_code == 302
    assert client.get(url, query).context["statistic"]["total"] == 2
