"""Compute a case's time budget using contacts and fields visible to the viewer."""

from collections.abc import Iterable
from dataclasses import dataclass
from itertools import groupby
from math import isfinite
from operator import itemgetter
from uuid import UUID

from django.db import models

from core.models import Case, DocumentType, DocumentTypeField, Event, FieldTemplate
from core.reporting.field_values import DURATION_REPORT_KEY, read_number_field
from core.services.compliance import user_can_see_field
from core.services.json_keys import ObjectKey
from core.services.system.field_types import NUMBER_VALUE_LIMIT


@dataclass(frozen=True)
class CaseTimeBudget:
    planned: int | None
    used: int | float
    contacts: int
    missing: int
    has_duration_field: bool
    billable: int | float = 0

    @property
    def remaining(self) -> int | float | None:
        return None if self.planned is None else self.planned - self.used

    @property
    def progress(self) -> int | float | None:
        return None if self.planned is None else min(self.used, self.planned)

    @property
    def utilization(self) -> float:
        return self.used / self.planned if self.planned else 0.0

    @property
    def level(self) -> str:
        if self.utilization > 1:
            return "over"
        if self.utilization >= 0.8:
            return "near"
        return "under"


def visible_duration_slugs(facility_id, user) -> dict:
    # Same binding rule as ``FeldBindung.leseschluessel`` for the report "counseling hours": every
    # active template with the key counts toward the cardinality, whatever its field type, and an
    # ambiguous type counts nothing (Refs #2515). Two deliberate differences: types excluded from
    # reports still belong to the case, and the read view must show the field.
    assignments = DocumentTypeField.objects.filter(
        field_template__is_active=True,
        field_template__report_key=DURATION_REPORT_KEY,
        document_type__facility_id=facility_id,
        document_type__entity_type=DocumentType.EntityType.EVENT,
    ).values_list(
        "document_type_id",
        "document_type__sensitivity",
        "field_template__sensitivity",
        "field_template__slug",
        "field_template__field_type",
        "field_template__show_in_read_views",
    )
    bindings: dict = {}
    for type_id, *binding in assignments:
        bindings.setdefault(type_id, []).append(binding)
    slugs = {}
    for type_id, candidates in bindings.items():
        if len(candidates) != 1:
            continue
        type_level, field_level, slug, field_type, show_in_read_views = candidates[0]
        if (
            show_in_read_views
            and field_type == FieldTemplate.FieldType.NUMBER
            and user_can_see_field(user, type_level, field_level)
        ):
            slugs[type_id] = slug
    return slugs


def contact_duration(data: dict, slug: str | None) -> int | float | None:
    minutes = read_number_field(data or {}, slug)
    if minutes is None or minutes < 0 or (isinstance(minutes, float) and not isfinite(minutes)):
        return None
    # Values stored before the input limit, or passed through encrypted, would overflow float sums.
    if minutes > NUMBER_VALUE_LIMIT:
        return None
    return minutes


def case_time_budget(case: Case, user) -> CaseTimeBudget | None:
    if case.time_budget_minutes is None:
        return None
    return case_contact_time(case, user)


def case_contact_time(case: Case, user) -> CaseTimeBudget:
    """Measure the case's visible contacts, also without a plan (the case file's contact head)."""
    slugs = visible_duration_slugs(case.facility_id, user)
    rows = (
        Event.objects.visible_to(user)
        .filter(facility_id=case.facility_id, case=case, is_deleted=False)
        .values_list("document_type_id", "data_json", "is_billable")
    )
    return summarize_contact_time(
        case.time_budget_minutes,
        ((contact_duration(data, slugs.get(type_id)), is_billable) for type_id, data, is_billable in rows),
        has_duration_field=any(slugs.values()),
    )


def summarize_contact_time(
    planned: int | None, durations: Iterable[tuple[int | float | None, bool]], *, has_duration_field: bool
) -> CaseTimeBudget:
    used: int | float = 0
    billable: int | float = 0
    contacts = missing = 0
    for minutes, is_billable in durations:
        contacts += 1
        if minutes is None:
            missing += 1
        else:
            used += minutes
            if is_billable:
                billable += minutes
    return CaseTimeBudget(planned, used, contacts, missing, has_duration_field, billable)


def case_time_budgets(facility_id, user, plans: dict[UUID, int]) -> dict[UUID, CaseTimeBudget]:
    """Measure visible contacts for a page, or for all matching plans when filtering or sorting."""
    if not plans:
        return {}
    slugs = visible_duration_slugs(facility_id, user)
    available = any(slugs.values())
    # Read only the value of each type's duration field, not the whole field content of every
    # contact; a type without a visible duration field yields NULL, like a missing value.
    duration = models.Case(
        *(
            models.When(document_type_id=type_id, then=ObjectKey(slug, "data_json"))
            for type_id, slug in slugs.items()
            if slug
        ),
        default=None,
        output_field=models.JSONField(),
    )
    contacts = (
        Event.objects.visible_to(user)
        .filter(facility_id=facility_id, case_id__in=plans, is_deleted=False)
        .annotate(duration_value=duration)
        .order_by("case_id")
        .values_list("case_id", "duration_value", "is_billable")
        .iterator(chunk_size=2000)
    )
    budgets = {case_id: CaseTimeBudget(plan, 0, 0, 0, available) for case_id, plan in plans.items()}
    for case_id, rows in groupby(contacts, key=itemgetter(0)):
        budgets[case_id] = summarize_contact_time(
            plans[case_id],
            ((contact_duration({"minutes": value}, "minutes"), billable) for _, value, billable in rows),
            has_duration_field=available,
        )
    return budgets
