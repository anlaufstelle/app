"""Article hold evidence and visibility, shared by editorial and retention paths."""

from django.core.exceptions import ValidationError
from django.utils.translation import gettext as _

from core.models import FieldTemplate, KnowledgeArticle, LegalHold
from core.services.compliance.sensitivity import user_can_see_field
from core.services.dynamic_data import format_dynamic_display_value, option_label_map
from core.services.file_vault.encryption import safe_decrypt

ARTICLE_HOLD = "KnowledgeArticle"


def article_holds(facility):
    return LegalHold.objects.for_facility(facility).filter(target_type=ARTICLE_HOLD, dismissed_at__isnull=True)


def articles_without_hold(facility):
    return KnowledgeArticle.objects.for_facility(facility).exclude(pk__in=article_holds(facility).values("target_id"))


def held_article_ids(facility, article_ids):
    """Articles among *article_ids* under an active hold, in one query; the rule of the writers below."""
    return set(article_holds(facility).filter(target_id__in=list(article_ids)).values_list("target_id", flat=True))


def assert_article_unheld(article):
    # Call after acquiring the article lock. A hold can be created while a writer waits.
    if held_article_ids(article.facility_id, [article.pk]):
        raise ValidationError(_("Für diesen Artikel besteht eine aktive Aufbewahrungssperre."))


def capture_article_schema(article):
    templates = {field.slug: field for field in FieldTemplate.objects.for_facility(article.facility_id)}
    fields = {}
    for values in article.revisions.values_list("data_json", flat=True).iterator():
        for slug, value in values.items():
            field = templates.get(slug)
            if field is None:
                continue
            metadata = fields.setdefault(
                slug,
                {"name": field.name, "field_type": field.field_type, "sensitivity": field.sensitivity, "options": {}},
            )
            if field.field_type in (FieldTemplate.FieldType.SELECT, FieldTemplate.FieldType.MULTI_SELECT):
                labels = option_label_map(field.options_json)
                value = safe_decrypt(value, default=None)
                selections = value if isinstance(value, list) else [value]
                metadata["options"].update(
                    {option: labels[option] for option in selections if isinstance(option, str) and option in labels}
                )
    document_type = article.document_type
    return {
        "document_type": {
            "id": str(document_type.pk),
            "slug": document_type.slug,
            "name": document_type.name,
            "sensitivity": document_type.sensitivity,
        },
        "fields": fields,
    }


def held_field_values(schema, revision, user, article):
    values = []
    stored_fields = schema["fields"]
    current_fields = {
        field.slug: field.sensitivity
        for field in FieldTemplate.objects.for_facility(article.facility_id).filter(slug__in=revision.data_json)
    }
    for slug, value in revision.data_json.items():
        metadata = stored_fields.get(slug)
        if not user_can_see_field(
            user, schema["document_type"]["sensitivity"], metadata["sensitivity"] if metadata else "high"
        ) or not user_can_see_field(user, article.document_type.sensitivity, current_fields.get(slug, "high")):
            continue
        value = safe_decrypt(value, default=_("[verschlüsselt]"))
        if not metadata:
            values.append((slug, value, True))
        elif metadata["field_type"] in (FieldTemplate.FieldType.SELECT, FieldTemplate.FieldType.MULTI_SELECT):
            selections = value if isinstance(value, list) else [value]
            labels = metadata["options"]
            rendered = [(labels.get(str(option), str(option)), str(option) not in labels) for option in selections]
            values.append(
                (metadata["name"], "\n".join(label for label, _ in rendered), any(missing for _, missing in rendered))
            )
        else:
            field = FieldTemplate(field_type=metadata["field_type"])
            values.append((metadata["name"], format_dynamic_display_value(value, field), False))
    return values
