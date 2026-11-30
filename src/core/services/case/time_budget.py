"""Compute a case's time budget using contacts and fields visible to the viewer."""

from dataclasses import dataclass
from math import isfinite

from core.models import Case, DocumentType, DocumentTypeField, Event, FieldTemplate
from core.reporting.field_values import DURATION_REPORT_KEY, read_number_field
from core.services.compliance import user_can_see_field


@dataclass(frozen=True)
class CaseTimeBudget:
    planned: int
    used: int | float
    contacts: int
    missing: int
    has_duration_field: bool

    @property
    def remaining(self) -> int | float:
        return self.planned - self.used

    @property
    def progress(self) -> int | float:
        return min(self.used, self.planned)


def case_time_budget(case: Case, user) -> CaseTimeBudget | None:
    if case.time_budget_minutes is None:
        return None

    # Same binding rule as ``FeldBindung.leseschluessel`` for the report "counseling hours": every
    # active template with the key counts toward the cardinality, whatever its field type, and an
    # ambiguous type counts nothing (Refs #2515). Two deliberate differences: types excluded from
    # reports still belong to the case, and the viewer must be allowed to see the field.
    assignments = DocumentTypeField.objects.filter(
        field_template__is_active=True,
        field_template__report_key=DURATION_REPORT_KEY,
        document_type__facility_id=case.facility_id,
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
    rows = (
        Event.objects.visible_to(user)
        .filter(facility_id=case.facility_id, case=case, is_deleted=False)
        .values_list("document_type_id", "data_json")
    )
    used: int | float = 0
    contacts = missing = 0
    for type_id, data in rows:
        contacts += 1
        minutes = read_number_field(data or {}, slugs.get(type_id))
        if minutes is None or minutes < 0 or (isinstance(minutes, float) and not isfinite(minutes)):
            missing += 1
            continue
        used += minutes
    return CaseTimeBudget(case.time_budget_minutes, used, contacts, missing, bool(slugs))
