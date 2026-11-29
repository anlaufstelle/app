"""Project protected report data to the configured published columns."""

import dataclasses
from collections.abc import Mapping

from core.models import Facility, ReportDisplaySetting
from core.reporting.base import DatasetBackend, DatasetResult, FieldSpec


def selectable_columns(backend: DatasetBackend) -> list[FieldSpec]:
    if not backend.supports_column_settings:
        return []
    return [spec for spec in backend.get_field_specs() if spec.key not in backend.fixed_columns]


def stored_columns(facility, backend: DatasetBackend) -> list[str]:
    if not backend.supports_column_settings or not isinstance(facility, Facility) or facility._state.adding:
        return []
    columns = (
        ReportDisplaySetting.objects.for_facility(facility)
        .filter(report_slug=backend.slug)
        .values_list("columns", flat=True)
        .first()
    )
    if not isinstance(columns, list):
        return []
    return list(dict.fromkeys(key for key in columns if isinstance(key, str)))


def _effective_columns(backend: DatasetBackend, configured: list[str]) -> tuple[FieldSpec, ...]:
    specs = backend.get_field_specs()
    selectable = {spec.key: spec for spec in specs if spec.key not in backend.fixed_columns}
    ordered = [selectable[key] for key in configured if key in selectable]
    if not ordered:
        return tuple(specs)
    for position, spec in enumerate(specs):
        if spec.key in backend.fixed_columns:
            ordered.insert(position, spec)
    return tuple(ordered)


def apply_display(backend: DatasetBackend, facility, result: DatasetResult) -> DatasetResult:
    """Run once, after suppression and before handing records to a renderer."""
    field_specs = _effective_columns(backend, stored_columns(facility, backend))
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
