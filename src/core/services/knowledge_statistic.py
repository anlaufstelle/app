"""Count knowledge articles by their first publication."""

from collections import Counter
from collections.abc import Mapping
from datetime import date, timedelta

from django.db.models import Count, OuterRef, Subquery
from django.db.models.fields.json import KeyTextTransform
from django.db.models.functions import TruncDate
from django.utils.functional import Promise

from core.models import Facility, KnowledgeArticleRevision
from core.services.dashboard.statistics import STATISTICS_MAX_CUSTOM_RANGE_DAYS
from core.services.knowledge_holds import articles_without_hold
from core.services.knowledge_schema import KNOWLEDGE_CATEGORY

UNCATEGORIZED = ":uncategorized"


def _interval_start(day: date, interval: str) -> date:
    if interval == "week":
        return day - timedelta(days=day.weekday())
    if interval == "month":
        return day.replace(day=1)
    if interval == "year":
        return date(day.year, 1, 1)
    return day


def _next_interval(day: date, interval: str) -> date:
    if interval in ("day", "week"):
        return day + timedelta(days=7 if interval == "week" else 1)
    if interval == "year":
        return date(day.year + 1, 1, 1)
    return date(day.year + 1, 1, 1) if day.month == 12 else date(day.year, day.month + 1, 1)


def _build_trend(by_day: Counter[date], date_from: date, date_to: date) -> tuple[str, list[tuple[date, int]]]:
    span = (date_to - date_from).days + 1
    interval = "year"
    for maximum_days, candidate in (
        (31, "day"),
        (90, "week"),
        (STATISTICS_MAX_CUSTOM_RANGE_DAYS + 1, "month"),
    ):
        if span <= maximum_days:
            interval = candidate
            break

    counts: Counter[date] = Counter()
    for day, count in by_day.items():
        counts[_interval_start(day, interval)] += count

    start, end = _interval_start(date_from, interval), _interval_start(date_to, interval)
    rows = []
    while start < end:
        rows.append((start, counts[start]))
        start = _next_interval(start, interval)
    rows.append((end, counts[end]))
    return interval, rows


def get_knowledge_statistic(
    facility: Facility,
    date_from: date | None,
    date_to: date,
    *,
    categories: Mapping[str, str | Promise],
    document_types: Mapping[str, str],
    category: str,
    document_type: str,
) -> dict:
    published = KnowledgeArticleRevision.objects.for_facility(facility).filter(published_at__isnull=False)
    live_articles = articles_without_hold(facility).filter(deleted_at__isnull=True)
    available = published.filter(article_id__in=live_articles.values("pk"))
    if date_from is None:
        date_from = (
            available.filter(published_at__date__lte=date_to)
            .order_by("published_at")
            .values_list(TruncDate("published_at"), flat=True)
            .first()
        ) or date_to

    first_publication = (
        published.filter(article_id=OuterRef("article_id"))
        .order_by("published_at", "created_at", "pk")
        .values("pk")[:1]
    )
    rows = (
        available.filter(
            pk=Subquery(first_publication),
            published_at__date__range=(date_from, date_to),
            article__document_type_id__in=[document_type] if document_type else document_types,
        )
        .annotate(day=TruncDate("published_at"), category_key=KeyTextTransform(KNOWLEDGE_CATEGORY, "data_json"))
        .values_list("day", "category_key", "article__document_type_id")
        .annotate(count=Count("pk"))
        .order_by()
    )
    by_category: Counter[str] = Counter()
    by_document_type: Counter[str] = Counter()
    by_day: Counter[date] = Counter()
    for day, category_key, type_id, count in rows.iterator():
        category_key = category_key if category_key in categories else UNCATEGORIZED
        if category and category_key != category:
            continue
        by_category[category_key] += count
        by_document_type[str(type_id)] += count
        by_day[day] += count

    interval, trend = _build_trend(by_day, date_from, date_to)
    return {
        "date_from": date_from,
        "total": by_day.total(),
        "by_category": [(categories[key], by_category[key]) for key in categories if by_category[key]],
        "by_document_type": [
            (document_types[key], by_document_type[key]) for key in document_types if by_document_type[key]
        ],
        "interval": interval,
        "trend": trend,
        "trend_max": max(1, max(count for _, count in trend)),
    }
