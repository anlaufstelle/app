"""Project protected report data to the configured published columns."""

import dataclasses
from collections.abc import Mapping

from core.models import Facility, ReportDisplaySetting
from core.reporting.base import DatasetBackend, DatasetResult, FieldSpec

Presentation = ReportDisplaySetting.Presentation


def selectable_columns(backend: DatasetBackend) -> list[FieldSpec]:
    if not backend.supports_column_settings:
        return []
    return [spec for spec in backend.get_field_specs() if spec.key not in backend.fixed_columns]


def stored_report_display(facility, backend: DatasetBackend) -> tuple[list[str], str]:
    if not backend.supports_column_settings or not isinstance(facility, Facility) or facility._state.adding:
        return [], Presentation.TABLE
    setting = (
        ReportDisplaySetting.objects.for_facility(facility)
        .filter(report_slug=backend.slug)
        .values_list("columns", "presentation")
        .first()
    )
    if setting is None:
        return [], Presentation.TABLE
    columns, presentation = setting
    return configured_columns(backend, columns), presentation


def stored_columns_value(order: list[str], shown: set[str]) -> list[dict]:
    """Storage form of a column choice: every offered key in order, shown or omitted."""
    return [{"key": key, "shown": key in shown} for key in order]


def configured_columns(backend: DatasetBackend, stored) -> list[str]:
    """Shown keys in their saved order, followed by columns the report gained since.

    A column the facility omitted stays omitted. A column the report added after
    the choice was saved is appended instead of silently missing (maintainer
    decision of 29.11.2026). An empty or unreadable value means "all columns".
    """
    if not isinstance(stored, list):
        return []
    entries = [
        entry
        for entry in stored
        if isinstance(entry, dict) and isinstance(entry.get("key"), str) and isinstance(entry.get("shown"), bool)
    ]
    if not entries:
        return []
    known = {entry["key"] for entry in entries}
    shown = [entry["key"] for entry in entries if entry["shown"]]
    added = [spec.key for spec in selectable_columns(backend) if spec.key not in known]
    return list(dict.fromkeys([*shown, *added]))


def effective_columns(backend: DatasetBackend, configured: list[str]) -> tuple[FieldSpec, ...]:
    specs = backend.get_field_specs()
    selectable = {spec.key: spec for spec in specs if spec.key not in backend.fixed_columns}
    ordered = [selectable[key] for key in configured if key in selectable]
    if not ordered:
        return tuple(specs)
    for position, spec in enumerate(specs):
        if spec.key in backend.fixed_columns:
            ordered.insert(position, spec)
    return tuple(ordered)


def apply_display(
    backend: DatasetBackend, facility, result: DatasetResult, *, columns: list[str] | None = None
) -> DatasetResult:
    """Run once, after suppression and before handing records to a renderer."""
    if columns is None:
        columns, _ = stored_report_display(facility, backend)
    field_specs = effective_columns(backend, columns)
    records = []
    for position, record in enumerate(result.records):
        if not isinstance(record, Mapping):
            raise TypeError(
                f"Reporting-Backend {backend.slug!r} ({type(backend).__name__}) liefert in "
                f"`DatasetResult.records` an Position {position} kein Mapping, sondern "
                f"{type(record).__name__!r}. Die Renderer projizieren ueber `record.get(key)` — "
                "ein Vertragsbruch faellt sonst erst mitten im Download auf, nachdem Status und "
                "Download-Header bereits gesendet wurden."
            )
        records.append({spec.key: record.get(spec.key) for spec in field_specs})
    return dataclasses.replace(result, records=records, field_specs=field_specs)


def bar_chart_fields(backend: DatasetBackend, field_specs) -> tuple[FieldSpec, FieldSpec] | None:
    if not backend.supports_column_settings or backend.bar_chart_fields is None:
        return None
    category, value = backend.bar_chart_fields
    if category == value:
        return None
    specs = {spec.key: spec for spec in field_specs}
    if category in specs and value in specs:
        return specs[category], specs[value]
    return None


def report_bar_chart(backend: DatasetBackend, result: DatasetResult, presentation: str) -> dict | None:
    """Use only the protected, projected category and count, in published order."""
    if presentation != Presentation.BAR or result.mode != "rows" or not result.records:
        return None
    fields = bar_chart_fields(backend, result.field_specs)
    if fields is None:
        return None

    category, value = fields
    labels = []
    values = []
    for row in result.records:
        label = row[category.key]
        count = row[value.key]
        if not isinstance(label, str) or (count is not None and (type(count) is not int or count < 0)):
            return None
        labels.append(label)
        values.append(count)
    return {"labels": labels, "values": values, "series_label": str(value.label)}
