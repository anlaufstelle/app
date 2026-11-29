"""Aggregate the validated count definition within the report's tenant and period."""

from django.db.models import Count

from core.models import Event
from core.reporting.base import DatasetResult
from core.reporting.definition import parse_report_definition


def build_definition_dataset(raw_definition, facility, date_from, date_to) -> DatasetResult:
    definition = parse_report_definition(raw_definition)
    grouping = definition.grouping
    fields = dict(grouping.fields)
    rows = (
        Event.objects.for_facility(facility)
        .filter(is_deleted=False, occurred_at__date__gte=date_from, occurred_at__date__lte=date_to)
        .values(grouping.identifier, *fields.values())
        .annotate(count=Count("id"))
        .order_by(grouping.order_by)
    )
    projection = fields | {"count": "count"}
    records = [{column: row[projection[column]] for column in definition.columns} for row in rows]
    for record in records:
        for column, value in record.items():
            if value is None:
                record[column] = ""
    return DatasetResult(
        mode="rows",
        records=records,
        summary={"total": sum(row["count"] for row in records)},
        completeness=[],
    )
