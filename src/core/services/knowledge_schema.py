"""Shared core fields and type-specific templates for the knowledge base."""

from django.core.exceptions import ValidationError
from django.utils.translation import gettext, gettext_noop
from django.utils.translation import gettext_lazy as _

from core.models import DocumentType, DocumentTypeField, FieldTemplate
from core.models.report_key import EXCLUDED
from core.services.dynamic_protection import configuration_write

KNOWLEDGE_TITLE = "artikel-titel"
KNOWLEDGE_CATEGORY = "artikel-kategorie"
KNOWLEDGE_BODY = "artikel-inhalt"

FIELD_TYPES = {
    KNOWLEDGE_TITLE: FieldTemplate.FieldType.TEXT,
    KNOWLEDGE_CATEGORY: FieldTemplate.FieldType.SELECT,
    KNOWLEDGE_BODY: FieldTemplate.FieldType.TEXTAREA,
}
FIELD_LABELS = {
    KNOWLEDGE_TITLE: gettext_noop("Artikeltitel"),
    KNOWLEDGE_CATEGORY: gettext_noop("Artikelkategorie"),
    KNOWLEDGE_BODY: gettext_noop("Artikelinhalt"),
}
CATEGORIES = {
    "ablaeufe": gettext_noop("Abläufe"),
    "checklisten": gettext_noop("Checklisten"),
    "notfallkontakte": gettext_noop("Notfallkontakte"),
    "hilfsangebote": gettext_noop("Hilfsangebote"),
    "internes": gettext_noop("Internes"),
}
PROTECTED_KNOWLEDGE_SCHEMA = _("Die Kernfelder der Wissensdatenbank sind geschützt.")
ARTICLE_FIELD_ERROR = _("Wissensartikel unterstützen Zusatzfelder ohne Dateiupload und mit eigener Feldkennung.")
ARTICLE_FORM_FIELDS = {"action", "revision"}
ARTICLE_FIELD_PROTECTION = {"field_type"}
PROTECTED_FIELDS = {
    "field_type",
    "is_active",
    "is_encrypted",
    "is_filterable",
    "is_required",
    "is_searchable",
    "sensitivity",
    "show_in_read_views",
}


def without_knowledge_core_templates(templates):
    """Drop the core templates of article types; each facility provisions its own."""
    return templates.exclude(
        slug__in=FIELD_TYPES,
        document_type_fields__document_type__entity_type=DocumentType.EntityType.KNOWLEDGE,
    )


def knowledge_category_label(key, label):
    """Localize seeded categories while retaining custom catalogue labels."""
    return gettext(label) if CATEGORIES.get(key) == label else label


def validate_knowledge_template(field, previous, update_fields=None):
    if previous is None:
        return
    is_core = previous.slug in FIELD_TYPES
    protected = PROTECTED_FIELDS if is_core else ARTICLE_FIELD_PROTECTION
    changed_fields = protected if update_fields is None else protected.intersection(update_fields)
    changed = any(getattr(field, name) != getattr(previous, name) for name in changed_fields)
    if not is_core and not changed:
        return
    if not previous.document_type_fields.filter(document_type__entity_type=DocumentType.EntityType.KNOWLEDGE).exists():
        return
    if not is_core:
        if not article_field_supported(field):
            raise ValidationError(ARTICLE_FIELD_ERROR)
        return
    if changed:
        raise ValidationError(PROTECTED_KNOWLEDGE_SCHEMA)
    if field.slug == KNOWLEDGE_CATEGORY and (update_fields is None or "options_json" in update_fields):
        from core.services.option_usage import option_slugs

        options = field.options_json
        if not isinstance(options, list) or any(
            not isinstance(option, dict)
            or not isinstance(option.get("slug"), str)
            or not isinstance(option.get("label"), str)
            for option in options
        ):
            raise ValidationError(_("Ungültige Artikelkategorien."))
        slugs = option_slugs(options)
        if (
            len(slugs) != len(options)
            or option_slugs(previous.options_json) - slugs
            or not any(option.get("is_active", True) for option in options)
        ):
            raise ValidationError(
                _("Artikelkategorien können umbenannt oder deaktiviert werden. Mindestens eine Kategorie bleibt aktiv.")
            )


def article_field_supported(template):
    return template.field_type != FieldTemplate.FieldType.FILE and template.slug not in ARTICLE_FORM_FIELDS


def knowledge_types(facility):
    return DocumentType.objects.for_facility(facility).filter(entity_type=DocumentType.EntityType.KNOWLEDGE)


def validate_knowledge_assignment(document_type, field_template, previous=None):
    if document_type.entity_type == DocumentType.EntityType.KNOWLEDGE:
        if not article_field_supported(field_template):
            raise ValidationError(ARTICLE_FIELD_ERROR)
        if field_template.slug in FIELD_TYPES and (
            FIELD_TYPES[field_template.slug] != field_template.field_type
            or not field_template.is_required
            or field_template.is_encrypted
            or field_template.sensitivity
        ):
            raise ValidationError(PROTECTED_KNOWLEDGE_SCHEMA)
    if (
        document_type.entity_type != DocumentType.EntityType.KNOWLEDGE
        and field_template.slug in FIELD_TYPES
        and field_template.document_type_fields.filter(
            document_type__entity_type=DocumentType.EntityType.KNOWLEDGE
        ).exists()
    ):
        raise ValidationError(PROTECTED_KNOWLEDGE_SCHEMA)
    if (
        previous is not None
        and (previous.document_type_id, previous.field_template_id) != (document_type.pk, field_template.pk)
        and previous.document_type.entity_type == DocumentType.EntityType.KNOWLEDGE
    ):
        raise ValidationError(PROTECTED_KNOWLEDGE_SCHEMA)


def _default_templates(facility):
    return [
        FieldTemplate(
            facility=facility,
            slug=slug,
            field_type=field_type,
            name=FIELD_LABELS[slug],
            options_json=[{"slug": value, "label": label} for value, label in CATEGORIES.items()]
            if slug == KNOWLEDGE_CATEGORY
            else [],
            is_required=True,
        )
        for slug, field_type in FIELD_TYPES.items()
    ]


def knowledge_field_templates(facility, document_type=None):
    """Read the configured fields or render a first form without writing configuration."""
    if document_type is None:
        core_fields = FieldTemplate.objects.for_facility(facility).filter(
            slug__in=FIELD_TYPES, document_type_fields__document_type__in=knowledge_types(facility)
        )
        by_slug = {field.slug: field for field in core_fields}
        return [by_slug.get(field.slug, field) for field in _default_templates(facility)]
    return list(
        FieldTemplate.objects.for_facility(facility)
        .filter(document_type_fields__document_type=document_type)
        .order_by("document_type_fields__sort_order", "slug")
    )


def _available_name(queryset, name):
    candidate = name
    suffix = 2
    while queryset.filter(name=candidate).exists():
        candidate = f"{name} ({suffix})"
        suffix += 1
    return candidate


def assign_knowledge_core_fields(document_type):
    """Attach the same core templates to each article type in a facility."""
    facility = document_type.facility
    templates = FieldTemplate.objects.for_facility(facility)
    with configuration_write(facility.pk):
        for position, default in enumerate(_default_templates(facility)):
            field = templates.filter(slug=default.slug).first()
            if field is None:
                field = default
                field.name = _available_name(templates, field.name)
                field.save()
            elif not field.document_type_fields.filter(document_type__in=knowledge_types(facility)).exists():
                raise ValidationError(_("Eine vorhandene Feldvorlage verwendet eine Kennung der Wissensdatenbank."))
            DocumentTypeField.objects.get_or_create(
                document_type=document_type, field_template=field, defaults={"sort_order": position}
            )


def ensure_knowledge_schema(facility):
    """Provision a standard type on first successful article write."""
    with configuration_write(facility.pk):
        document_types = DocumentType.objects.for_facility(facility)
        existing = knowledge_types(facility).first()
        if existing is not None:
            return existing
        document_type = document_types.create(
            facility=facility,
            name=_available_name(document_types, "Wissensartikel"),
            entity_type=DocumentType.EntityType.KNOWLEDGE,
            report_key=EXCLUDED,
        )
        assign_knowledge_core_fields(document_type)
        return document_type
