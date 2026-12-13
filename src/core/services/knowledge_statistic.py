"""Count knowledge articles by their first publication, optionally summing a number field."""

from collections import Counter, defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import NamedTuple

from django.db.models import Count, OuterRef, Subquery
from django.db.models.fields.json import KeyTextTransform
from django.db.models.functions import TruncDate
from django.utils.functional import Promise

from core.models import Facility, FieldTemplate, KnowledgeArticleRevision, User
from core.services.account_labels import account_label
from core.services.dashboard.statistics import STATISTICS_MAX_CUSTOM_RANGE_DAYS
from core.services.field_measures import NO_VALUE, measure_aggregates
from core.services.knowledge_holds import articles_without_hold
from core.services.knowledge_schema import KNOWLEDGE_CATEGORY

UNCATEGORIZED = ":uncategorized"
# The value of a measure is read from the version readers see; the first publication only dates it.
MEASURE_SOURCE = "article__published_revision__data_json"


class BreakdownRow(NamedTuple):
    """One line of a breakdown; ``sum`` and ``average`` stay empty without a measure or without any value."""

    label: str
    articles: int
    with_value: int
    sum: Decimal | None
    average: Decimal | None


@dataclass
class _Tally:
    count: int = 0
    with_value: int = 0
    total: Decimal = Decimal(0)

    def add(self, count: int, with_value: int, total: Decimal | None) -> None:
        self.count += count
        self.with_value += with_value
        self.total += total or 0

    def sum(self) -> Decimal | None:
        return self.total if self.with_value else None

    def average(self) -> Decimal | None:
        return self.total / self.with_value if self.with_value else None

    def row(self, label: str) -> BreakdownRow:
        return BreakdownRow(label, self.count, self.with_value, self.sum(), self.average())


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


def _build_trend(
    by_day: Mapping[date, int] | Mapping[date, Decimal], date_from: date, date_to: date
) -> tuple[str, list[tuple[date, int | Decimal]]]:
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

    counts: dict[date, int | Decimal] = {}
    for day, count in by_day.items():
        start = _interval_start(day, interval)
        counts[start] = counts.get(start, 0) + count

    start, end = _interval_start(date_from, interval), _interval_start(date_to, interval)
    rows = []
    while start < end:
        rows.append((start, counts.get(start, 0)))
        start = _next_interval(start, interval)
    rows.append((end, counts.get(end, 0)))
    return interval, rows


def _author_labels(facility: Facility, author_ids: set) -> dict:
    """Display name per author id; accounts that are gone or not of this facility have none."""
    accounts = User.objects.filter(facility=facility, pk__in=author_ids).in_bulk()
    labels = {}
    for author_id in author_ids:
        state, name = account_label(accounts.get(author_id), facility.pk)
        labels[author_id] = name if state == "value" else None
    return labels


def get_knowledge_statistic(
    facility: Facility,
    date_from: date | None,
    date_to: date,
    *,
    categories: Mapping[str, str | Promise],
    document_types: Mapping[str, str],
    category: str,
    document_type: str,
    measure: FieldTemplate | None = None,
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
    # Category, type and day name the article by its first publication, so a row's count and sum mean the same
    # articles; only the number comes from the version readers see.
    rows = (
        available.filter(
            pk=Subquery(first_publication),
            published_at__date__range=(date_from, date_to),
            article__document_type_id__in=[document_type] if document_type else document_types,
        )
        .annotate(day=TruncDate("published_at"), category_key=KeyTextTransform(KNOWLEDGE_CATEGORY, "data_json"))
        .values_list("day", "category_key", "article__document_type_id", "article__created_by_id")
        .annotate(count=Count("pk"), **(measure_aggregates(measure, MEASURE_SOURCE) if measure else {}))
        .order_by()
    )
    by_category: dict[str, _Tally] = {}
    by_document_type: dict[str, _Tally] = {}
    by_author: dict = {}
    by_day: Counter[date] = Counter()
    sum_by_day: defaultdict[date, Decimal] = defaultdict(Decimal)
    overall = _Tally()
    for day, category_key, type_id, author_id, count, *measured in rows.iterator():
        category_key = category_key if category_key in categories else UNCATEGORIZED
        if category and category_key != category:
            continue
        total, with_value = measured if measured else (None, 0)
        for tallies, key in ((by_category, category_key), (by_document_type, str(type_id)), (by_author, author_id)):
            tallies.setdefault(key, _Tally()).add(count, with_value, total)
        overall.add(count, with_value, total)
        by_day[day] += count
        sum_by_day[day] += total or 0

    labels = _author_labels(facility, {key for key in by_author if key is not None})
    authors: dict[str | None, _Tally] = {}
    named: list[tuple[str, _Tally]] = []
    for author_id, tally in by_author.items():
        label = labels.get(author_id)
        if label is None:
            authors.setdefault(None, _Tally()).add(tally.count, tally.with_value, tally.total)
        else:
            named.append((label, tally))
    named.sort(key=lambda item: item[0].casefold())
    author_rows = [tally.row(label) for label, tally in named]
    if None in authors:
        author_rows.append(authors[None].row(NO_VALUE))

    interval, trend = _build_trend(by_day, date_from, date_to)
    statistic = {
        "date_from": date_from,
        "total": by_day.total(),
        "by_category": [(categories[key], by_category[key].count) for key in categories if key in by_category],
        "by_document_type": [
            (document_types[key], by_document_type[key].count) for key in document_types if key in by_document_type
        ],
        "by_author": author_rows,
        "interval": interval,
        "trend": trend,
        "trend_max": max(1, max(count for _, count in trend)),
        "measure": None,
    }
    if measure:
        _, sum_trend = _build_trend(sum_by_day, date_from, date_to)
        statistic["measure"] = {
            "slug": measure.slug,
            "label": measure.name,
            "sum": overall.sum(),
            "average": overall.average(),
            "with_value": overall.with_value,
            "by_category": [by_category[key].row(str(categories[key])) for key in categories if key in by_category],
            "by_document_type": [
                by_document_type[key].row(document_types[key]) for key in document_types if key in by_document_type
            ],
            "trend": sum_trend,
            "trend_max": max(1, *(value for _, value in sum_trend)),
        }
    return statistic
