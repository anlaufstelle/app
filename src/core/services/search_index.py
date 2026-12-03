"""One eligible plaintext search index for people, cases and contacts."""

from django.db import transaction
from django.db.models import F, Q

from core.models import Case, Client, DocumentType, Event

SEARCH_SOURCE_FIELDS = frozenset(
    {"data_json", "document_type", "document_type_id", "is_deleted", "is_active", "anonymized_at"}
)
SEARCH_STATE_FIELDS = ("is_deleted", "is_active", "anonymized_at")
SEARCH_INDEX_MODELS = (Client, Case, Event)


def search_label_or_index(queryset, query: str, *, label: str):
    """Search an already scoped person or case queryset and mark field-only hits."""
    if not query:
        return queryset

    label_match = Q(**{f"{label}__ilike": query})
    field_match = Q(
        search_text__ilike=query,
        document_type__sensitivity=DocumentType.Sensitivity.NORMAL,
        document_type__facility_id=F("facility_id"),
        document_type__entity_type=queryset.model._meta.model_name,
    )
    return queryset.filter(label_match | field_match).annotate(field_search_match=~label_match)


def clears_search_index(record, update_fields):
    """Only explicitly persisted flags prove the index is empty without reloading."""
    return update_fields is not None and (
        ("is_deleted" in update_fields and record.is_deleted is True)
        or ("is_active" in update_fields and getattr(record, "is_active", True) is False)
    )


def compute_search_text(data_json, document_type, *, field_meta=None):
    """Build the plaintext dynamic index using effective sensitivity (ADR-016/043).

    Only unencrypted fields whose effective sensitivity is Normal are indexed:
    the higher of document-type and field levels must have rank zero. An empty
    field level inherits the document-type level. Elevated, High and unknown
    levels are excluded at write time, including inheriting fields in sensitive
    types (Refs #2525). Unknown levels fail closed through the central policy.

    Unassigned slugs, file markers and legacy encrypted marker dictionaries are
    excluded. Pseudonym search remains a separate, role-scoped read path.
    """
    if not data_json:
        return ""
    if document_type is None or document_type.pk is None:
        return ""

    from core.services.compliance.sensitivity import field_is_search_indexed

    # Refs #2525: read type and field protection in one current DB snapshot.
    # A loaded event/type relation may predate a configuration transaction.
    # Missing scoped types yield no assignments and therefore an empty index.
    if field_meta is None:
        field_meta = {
            dtf.field_template.slug: (dtf.document_type.sensitivity, dtf.field_template)
            for dtf in document_type.fields.filter(
                document_type__facility_id=document_type.facility_id,
                field_template__facility_id=document_type.facility_id,
            ).select_related("document_type", "field_template")
        }

    parts: list[str] = []
    for slug, value in data_json.items():
        metadata = field_meta.get(slug)
        if metadata is None:
            continue
        current_sensitivity, ft = metadata
        if not field_is_search_indexed(current_sensitivity, ft):
            continue
        if isinstance(value, dict):
            # Exclude file markers and legacy encrypted marker dictionaries.
            continue
        if isinstance(value, list):
            parts.extend(str(v) for v in value if v is not None and not isinstance(v, (dict, list)))
        elif value is not None and value != "":
            parts.append(str(value))
    return " ".join(parts)


def compute_record_search_text(record, *, field_meta=None):
    """Deletion state and facility ownership bound every index entry point."""
    if (
        record.is_deleted
        or not getattr(record, "is_active", True)
        or getattr(record, "anonymized_at", None) is not None
        or record.document_type_id is None
        or record.document_type.facility_id != record.facility_id
    ):
        return ""
    return compute_search_text(record.data_json, record.document_type, field_meta=field_meta)


@transaction.atomic
def _rebuild_search_indexes(facility, models, *, dry_run=False, document_type_ids=None):
    """Update derived columns only, in the shared person/case/contact lock order."""
    from core.services.dynamic_protection import lock_dynamic_protection

    lock_dynamic_protection(facility.pk)
    checked = changed = 0
    for model in models:
        records = model.objects.for_facility(facility).select_related("document_type").order_by("pk")
        if document_type_ids is not None:
            records = records.filter(document_type_id__in=document_type_ids)
        if not dry_run:
            records = records.select_for_update(of=("self",))
        for record in records.iterator(chunk_size=500):
            checked += 1
            search_text = compute_record_search_text(record)
            if search_text == record.search_text:
                continue
            changed += 1
            if not dry_run:
                model.objects.for_facility(facility).filter(pk=record.pk).update(search_text=search_text)
    return checked, changed


def rebuild_search_indexes(facility, *, dry_run=False, document_type_ids=None):
    return _rebuild_search_indexes(facility, SEARCH_INDEX_MODELS, dry_run=dry_run, document_type_ids=document_type_ids)
