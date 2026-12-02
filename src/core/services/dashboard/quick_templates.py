"""Quick-template visibility, validated defaults and create links."""

from collections.abc import Mapping
from urllib.parse import urlencode

from django import forms
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils.translation import gettext as _

from core.models import Client, DocumentType, FieldTemplate, QuickTemplate, WorkItem
from core.modules import DOCUMENT_TYPE_MODULES, facility_features
from core.services.compliance import allowed_sensitivities_for_user, effective_sensitivity, user_can_see_document_type
from core.services.system.field_types import active_option_slugs

EntityType = DocumentType.EntityType
CORE_VALUES_KEY = "__form__"
CREATE_ROUTES = {
    EntityType.EVENT: "event_create",
    EntityType.CLIENT: "client_create",
    EntityType.CASE: "case_create",
    EntityType.WORKITEM: "workitem_create",
    EntityType.KNOWLEDGE: "knowledge_create",
}


def can_use_templates(user, entity_type):
    if not getattr(user, "is_authenticated", False):
        return False
    if entity_type == EntityType.EVENT:
        return user.is_assistant_or_above
    if entity_type == EntityType.KNOWLEDGE:
        return user.is_lead_or_admin
    return entity_type in EntityType.values and user.is_staff_or_above


def _visible_templates(user, facility, entity_type):
    if facility is None or getattr(user, "facility_id", None) != facility.pk:
        return QuickTemplate.objects.none()
    features = facility_features(facility)
    allowed = [
        kind
        for kind in EntityType
        if (entity_type is None or kind == entity_type)
        and can_use_templates(user, kind)
        and (kind not in DOCUMENT_TYPE_MODULES or DOCUMENT_TYPE_MODULES[kind] in features)
    ]
    return (
        QuickTemplate.objects.for_facility(facility)
        .filter(
            is_active=True,
            document_type__facility=facility,
            document_type__is_active=True,
            document_type__entity_type__in=allowed,
            document_type__sensitivity__in=allowed_sensitivities_for_user(user) if allowed else (),
        )
        .select_related("document_type")
    )


def list_templates_for_user(user, facility, entity_type=EntityType.EVENT):
    """List active templates for a create form, or for all allowed dashboard blocks."""
    return list(_visible_templates(user, facility, entity_type))


def template_url(template, *, client=None, case=None):
    entity_type = template.document_type.entity_type
    params = {"template": template.pk}
    if entity_type == EntityType.EPISODE:
        url = (
            reverse("core:episode_create", kwargs={"case_pk": case})
            if case
            else reverse("core:quick_template_episode_case")
        )
    else:
        url = reverse("core:" + CREATE_ROUTES[entity_type])
        if client and entity_type in (EntityType.EVENT, EntityType.CASE, EntityType.WORKITEM):
            params["client"] = client
        if case and entity_type == EntityType.EVENT:
            params["case"] = case
    return f"{url}?{urlencode(params)}"


def _filter_active_choices(field_template, value):
    """Entfernt deaktivierte SELECT/MULTI_SELECT-Werte.

    Siehe #2 in #494: Templates sollen sich bei Option-
    Deaktivierung automatisch "heilen".
    """
    active = active_option_slugs(field_template.options_json)
    if field_template.field_type == FieldTemplate.FieldType.SELECT:
        return value if isinstance(value, str) and value in active else None
    if field_template.field_type == FieldTemplate.FieldType.MULTI_SELECT:
        if not isinstance(value, list):
            return []
        return [v for v in value if isinstance(v, str) and v in active]
    return value


def template_dynamic_fields(document_type, *, inactive_slugs=frozenset()):
    from core.services.dynamic_data import build_field_template_lookup

    return [
        field
        for field in build_field_template_lookup(document_type, ordered=True).values()
        if (field.is_active or field.slug in inactive_slugs)
        and not field.is_encrypted
        and field.field_type != FieldTemplate.FieldType.FILE
        and effective_sensitivity(document_type.sensitivity, field.sensitivity) == 0
    ]


def filter_prefilled_data(document_type, raw_data, *, inactive_slugs=frozenset()):
    """Project active dynamic fields and choices that may be prefilled."""
    if not isinstance(raw_data, Mapping) or not raw_data:
        return {}

    cleaned = {}
    for field in template_dynamic_fields(document_type, inactive_slugs=inactive_slugs):
        if field.slug not in raw_data:
            continue
        filtered_value = _filter_active_choices(field, raw_data[field.slug])
        if filtered_value is None:
            continue
        if field.field_type == FieldTemplate.FieldType.MULTI_SELECT and not filtered_value:
            continue
        cleaned[field.slug] = filtered_value
    return cleaned


def template_core_fields(document_type):
    """Forms for fixed creation fields approved as reusable defaults."""
    if document_type.sensitivity != DocumentType.Sensitivity.NORMAL:
        return {}
    entity_type = document_type.entity_type
    if entity_type == EntityType.CLIENT:
        choices = [("", "---------"), *Client.ContactStage.choices]
        return {"contact_stage": forms.ChoiceField(label=_("Kontaktstufe"), choices=choices, required=False)}
    fields = {}
    if entity_type in (EntityType.CASE, EntityType.EPISODE, EntityType.WORKITEM):
        fields["title"] = forms.CharField(label=_("Titel"), max_length=200, required=False)
    if entity_type == EntityType.WORKITEM:
        fields["item_type"] = forms.ChoiceField(
            label=_("Art"), choices=[("", "---------"), *WorkItem.ItemType.choices], required=False
        )
        fields["priority"] = forms.ChoiceField(
            label=_("Priorität"), choices=[("", "---------"), *WorkItem.Priority.choices], required=False
        )
    return fields


def _core_values(document_type, data):
    raw_values = data.get(CORE_VALUES_KEY, {}) if isinstance(data, Mapping) else {}
    if not isinstance(raw_values, Mapping) or not raw_values:
        return {}
    values = {}
    for name, field in template_core_fields(document_type).items():
        value = raw_values.get(name)
        if not isinstance(value, str):
            continue
        try:
            cleaned = field.clean(value)
        except ValidationError:
            continue
        if cleaned:
            values[name] = cleaned
    return values


def filter_template_data(document_type, data):
    values = filter_prefilled_data(document_type, data)
    if core_values := _core_values(document_type, data):
        values[CORE_VALUES_KEY] = core_values
    return values


def template_form_defaults(template):
    return _core_values(template.document_type, template.prefilled_data)


def apply_template(template, form_data=None):
    """Füllt fehlende Felder in ``form_data`` mit Template-Werten.

    Bestehende Werte in ``form_data`` werden *nicht* überschrieben — das
    Template liefert nur Defaults. ``prefilled_data`` wird vor dem Merge
    durch :func:`filter_prefilled_data` geleitet, damit zwischenzeitlich
    deaktivierte Options oder erhöhte Sensitivitäten nicht durchschlagen.
    """
    merged = dict(form_data or {})
    cleaned = filter_prefilled_data(template.document_type, template.prefilled_data or {})
    for slug, value in cleaned.items():
        if slug not in merged or merged[slug] in (None, "", []):
            merged[slug] = value
    return merged


def get_template_for_user(user, facility, template_id, entity_type=EntityType.EVENT):
    """Fetch an allowed template for the target creation flow."""
    if not template_id:
        return None
    try:
        return _visible_templates(user, facility, entity_type).get(pk=template_id)
    except (QuickTemplate.DoesNotExist, ValidationError, ValueError):
        return None


def get_templates_for_document_type(user, facility, document_type):
    """Liefert sichtbare aktive Templates für genau einen DocumentType.

    M2 (Refs #1058, F-2): ``document_type`` muss zusätzlich ein
    Event-Typ sein — Defense-in-Depth, konsistent mit den beiden anderen
    Funktionen dieses Moduls (der einzige heutige Aufrufer,
    ``EventCreateView.get``, uebergibt ohnehin nur bereits entity_type-
    gefilterte ``default_doc_type``-Werte).
    """
    if not isinstance(document_type, DocumentType) or not user_can_see_document_type(user, document_type):
        return []
    return list(_visible_templates(user, facility, EntityType.EVENT).filter(document_type=document_type))
