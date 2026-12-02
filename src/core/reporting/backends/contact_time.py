"""Documented contact time with shared suppression and guarded subtotals."""

from collections import Counter
from dataclasses import replace
from fractions import Fraction

from django.utils.translation import gettext_lazy as _

from core.models import DocumentType, Event, FieldTemplate
from core.reporting.base import (
    Anforderung,
    BindungsEintrag,
    CompletenessIssue,
    DatasetBackend,
    DatasetResult,
    FeldBindung,
    FieldSpec,
    doppelbindungs_issues,
    project_records,
    stamp_threshold,
)
from core.reporting.data_source import TYPED_EVENTS
from core.reporting.external_report import (
    ORDER_INPUT,
    _Breakdown,
    _get_threshold,
    _suppress_small,
    apply_residual_guard,
    build_shared_document_type_counts,
)
from core.reporting.field_values import DURATION_REPORT_KEY, json_number
from core.reporting.registry import register_backend
from core.services.case.time_budget import contact_duration

_DURATION_FIELD = FeldBindung(
    (BindungsEintrag(DURATION_REPORT_KEY, _("Minuten"), slugs=("dauer",)),),
    bindet="report_key",
    field_type=FieldTemplate.FieldType.NUMBER,
)
_MISSING_CODE = "missing_field_values"
_MISSING_MESSAGE = _("Ereignisse ohne verwertbare Dauer sind in den Minutensummen nicht enthalten")
_MINUTE_KEYS = ("minutes", "billable_minutes", "case_minutes")
_SUM_KEYS = ("events", *_MINUTE_KEYS)


@register_backend("contact-time")
class ContactTimeBackend(DatasetBackend):
    name = _("Zeitauswertung")
    description = _("Summiert dokumentierte Minuten nach Kontaktart, Abrechenbarkeit und Fallbezug.")
    population = TYPED_EVENTS
    required_module = "time_budget"
    value_columns = frozenset(_SUM_KEYS)
    disclosure_dimensions = frozenset({"event_counts"})
    feld_bindungen = (_DURATION_FIELD,)
    verfuegbarkeit = (Anforderung(feld_bindungen=(_DURATION_FIELD,), entity_type=DocumentType.EntityType.EVENT),)
    _EXPORT_BREAKDOWN = _Breakdown("records", "events_total", ORDER_INPUT, count_key="events")

    def contributions_for_type(self, document_type, facility, **kwargs):
        if not document_type.is_active:
            return ()
        return super().contributions_for_type(document_type, facility, **kwargs)

    def get_field_specs(self) -> list[FieldSpec]:
        return [
            FieldSpec("document_type", _("Kontaktart")),
            FieldSpec("events", _("Ereignisse")),
            FieldSpec("minutes", _("Minuten gesamt")),
            FieldSpec("billable_minutes", _("Davon abrechenbar")),
            FieldSpec("case_minutes", _("Davon mit Fallbezug")),
        ]

    def build_dataset(self, facility, date_from, date_to) -> DatasetResult:
        binding = _DURATION_FIELD.leseschluessel(facility, entity_type=DocumentType.EntityType.EVENT)
        type_ids = set(binding.je_typ).union(binding.doppelt)
        kinds = (
            DocumentType.objects.for_facility(facility).filter(pk__in=type_ids, is_active=True).order_by("name", "pk")
        )
        rows = {
            kind.pk: {
                "document_type": kind.name,
                "events": 0,
                "minutes": Fraction(),
                "billable_minutes": Fraction(),
                "case_minutes": Fraction(),
                "contributors_by_part": Counter(),
            }
            for kind in kinds
        }
        events = (
            Event.objects.for_facility(facility)
            .filter(document_type_id__in=rows, is_deleted=False, occurred_at__date__range=(date_from, date_to))
            .values_list("document_type_id", "data_json", "is_billable", "case_id")
        )
        missing = 0
        for type_id, data, billable, case_id in events.iterator(chunk_size=2000):
            row = rows[type_id]
            row["events"] += 1
            duration = contact_duration(data, binding.je_typ.get(type_id)) if isinstance(data, dict) else None
            if duration is None:
                missing += 1
                continue
            minutes = Fraction(str(duration))
            with_case = case_id is not None
            row["contributors_by_part"][billable, with_case] += 1
            row["minutes"] += minutes
            if billable:
                row["billable_minutes"] += minutes
            if with_case:
                row["case_minutes"] += minutes

        return DatasetResult(
            mode="rows",
            records=[row for row in rows.values() if row["events"]],
            summary={"published_counts": build_shared_document_type_counts(facility, date_from, date_to)},
            completeness=[
                CompletenessIssue(_MISSING_CODE, _MISSING_MESSAGE, "warning", count=missing or None),
                *doppelbindungs_issues(replace(binding, doppelt=tuple(pk for pk in binding.doppelt if pk in rows))),
            ],
        )

    def prepare_export(self, facility, result: DatasetResult) -> DatasetResult:
        threshold = _get_threshold(facility)
        counts = result.summary["published_counts"]
        visible = []
        for raw in result.records:
            name = raw["document_type"]
            if name not in counts:
                continue
            row = dict(raw)
            if counts[name] != row["events"]:
                row.update(dict.fromkeys(_SUM_KEYS))
            else:
                parts = row["contributors_by_part"].values()
                contributors = sum(parts)
                if contributors < threshold or 0 < row["events"] - contributors < threshold:
                    row.update(dict.fromkeys(_MINUTE_KEYS))
                elif any(value < threshold for value in parts):
                    # A published subtotal and its complements can isolate an intersection.
                    row["billable_minutes"] = row["case_minutes"] = None
            visible.append(row)

        sums = {
            key: sum(row[key] for row in visible)
            if visible and len(visible) == len(result.records) and all(row[key] is not None for row in visible)
            else None
            for key in _SUM_KEYS
        }
        view = {
            "records": _suppress_small(
                visible, threshold, count_key="events", margin=sums["events"], order=ORDER_INPUT
            ),
            "events_total": sums["events"],
        }
        apply_residual_guard(view, threshold, (self._EXPORT_BREAKDOWN,))
        visible = view.get("records", [])
        sums["events"] = view["events_total"]
        for row in visible:
            if row["suppressed"]:
                row.update(dict.fromkeys(_MINUTE_KEYS))
        if sums["events"] is None or any(row["suppressed"] for row in visible):
            sums.update(dict.fromkeys(_MINUTE_KEYS))

        if any(value is not None for value in sums.values()):
            visible.append({"document_type": _("Gesamt"), **sums})
        for row in visible:
            for key in _MINUTE_KEYS:
                if row[key] is not None:
                    row[key] = json_number(row[key])
        summary = stamp_threshold(
            {
                f"{key}_total": json_number(value) if isinstance(value, Fraction) else value
                for key, value in sums.items()
            },
            threshold,
        )
        return replace(
            result,
            records=project_records(visible, self.get_field_specs()),
            summary=summary,
            completeness=[replace(issue, count=None) for issue in result.completeness],
        )
