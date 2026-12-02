"""Compute a case's time budget using contacts and fields visible to the viewer."""

from collections.abc import Iterable
from dataclasses import dataclass
from itertools import groupby
from math import isfinite
from operator import itemgetter
from uuid import UUID

from core.models import Case, DocumentType, DocumentTypeField, Event, FieldTemplate
from core.reporting.field_values import DURATION_REPORT_KEY, read_number_field
from core.services.compliance import user_can_see_field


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
    # reports still belong to the case, and the viewer must be allowed to see the field.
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
    )
    bindings: dict = {}
    for type_id, *binding in assignments:
        bindings.setdefault(type_id, []).append(binding)
    slugs = {}
    for type_id, candidates in bindings.items():
        if len(candidates) != 1:
            continue
        type_level, field_level, slug, field_type = candidates[0]
        if field_type == FieldTemplate.FieldType.NUMBER and user_can_see_field(user, type_level, field_level):
            slugs[type_id] = slug
    return slugs


def contact_duration(data: dict, slug: str | None) -> int | float | None:
    minutes = read_number_field(data or {}, slug)
    if minutes is None or minutes < 0 or (isinstance(minutes, float) and not isfinite(minutes)):
        return None
    return minutes


def case_time_budget(case: Case, user) -> CaseTimeBudget | None:
    if case.time_budget_minutes is None:
        return None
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
    contacts = (
        Event.objects.visible_to(user)
        .filter(facility_id=facility_id, case_id__in=plans, is_deleted=False)
        .order_by("case_id")
        .values_list("case_id", "document_type_id", "data_json", "is_billable")
        .iterator(chunk_size=2000)
    )
    budgets = {case_id: CaseTimeBudget(plan, 0, 0, 0, available) for case_id, plan in plans.items()}
    for case_id, rows in groupby(contacts, key=itemgetter(0)):
        budgets[case_id] = summarize_contact_time(
            plans[case_id],
            ((contact_duration(data, slugs.get(type_id)), billable) for _, type_id, data, billable in rows),
            has_duration_field=available,
        )
    return budgets
