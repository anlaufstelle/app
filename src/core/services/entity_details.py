"""Source protection and loss accounting for dynamic document type changes."""

from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

from core.services.compliance import user_can_see_document_type, user_can_see_field
from core.services.dynamic_data import (
    build_field_template_lookup,
    count_filled_dynamic_values,
    orphan_gating_sensitivity,
    resolve_orphan_field_templates,
)
from core.services.file_vault import safe_decrypt

WORKITEM_DETAIL_NAMES = {slug: f"detail_{slug}" for slug in ("priority", "recurrence")}
_DETAIL_SLUGS = {name: slug for slug, name in WORKITEM_DETAIL_NAMES.items()}


def detail_input_name(entity_type, slug):
    # Existing task types can have these slugs. Only the submitted name changes.
    if entity_type == "workitem":
        return WORKITEM_DETAIL_NAMES.get(slug, slug)
    return slug


def detail_slug(input_name):
    """The field behind an input name; no slug holds the underscore of a changed name."""
    return _DETAIL_SLUGS.get(input_name, input_name)


def visible_stored_details(record, user):
    """Filter ciphertext by the source type and field protection before decryption."""
    from core.models import DocumentType, FieldTemplate

    values = dict(record.data_json or {})
    if not values or user is None:
        return values
    source = record.document_type
    if source is not None and not user_can_see_document_type(user, source):
        return {}
    if source is not None:
        fields = build_field_template_lookup(source)
        fields.update(resolve_orphan_field_templates(source, set(values) - set(fields)))
    else:
        # A previously untyped record still carries the field's own protection.
        fields = {
            field.slug: field
            for field in FieldTemplate.objects.for_facility(record.facility_id).filter(slug__in=values)
        }
    source_level = source.sensitivity if source is not None else DocumentType.Sensitivity.NORMAL
    return {
        slug: value
        for slug, value in values.items()
        if user_can_see_field(user, source_level, orphan_gating_sensitivity(fields.get(slug)))
    }


def changes_hidden_source_values(*, old_type_id, selected_type_id, old_data, visible_old_data):
    """Reject type changes when any stored value is outside the actor's source scope."""
    return old_type_id != selected_type_id and bool(old_data.keys() - visible_old_data.keys())


#: The code of the refusal below; a view shows it at the type field like the form does.
HIDDEN_SOURCE_VALUES_CODE = "hidden_source_values"


def refuse_hidden_source_values(record, document_type, user):
    """Refuse a type change that would drop a stored value *user* may not read (Refs #3386).

    The edit form decides this with :func:`changes_hidden_source_values` when it
    is checked. A field can be restricted after that and before the caller holds
    the facility's protection gate, so the service decides again on the locked
    *record*. The answer is the one of the form; it names neither a field nor a
    value.
    """
    if changes_hidden_source_values(
        old_type_id=record.document_type_id,
        selected_type_id=document_type.pk if document_type is not None else None,
        old_data=record.data_json or {},
        visible_old_data=visible_stored_details(record, user),
    ):
        refusal = ValidationError(_("Keine Berechtigung für diesen Dokumentationstyp."), code=HIDDEN_SOURCE_VALUES_CODE)
        raise ValidationError({"document_type": refusal})


def require_confirmed_type_loss(record, document_type, *, confirmed):
    """Require explicit consent for filled fields outside the target schema."""
    if record.document_type_id == (document_type.pk if document_type else None):
        return 0
    allowed = set(document_type.fields.values_list("field_template__slug", flat=True)) if document_type else set()
    removed = {
        slug: safe_decrypt(value, default=value) for slug, value in record.data_json.items() if slug not in allowed
    }
    count = count_filled_dynamic_values(removed)
    if count and not confirmed:
        raise ValidationError(
            {"document_type": _("Bitte bestätigen Sie den Verlust der ausgefüllten Zusatzfelder beim Typwechsel.")}
        )
    return count


def entity_details_context(form):
    """Keep loss warnings tied to the original stored values after validation."""
    count = count_filled_dynamic_values(
        {
            slug: safe_decrypt(value, default=value) if slug in form.details_visible_old_data else value
            for slug, value in form.details_old_data.items()
        }
    )
    return {
        "data_form": form.data_form,
        "dynamic_values_at_risk": {"field_values": count, "files": 0} if count else None,
        "original_document_type_id": form.details_old_type_id,
    }
