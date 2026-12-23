"""Protect field templates whose slug still carries stored values.

``DocumentTypeField.field_template`` is ``CASCADE``: deleting a template removes
its assignments, while the values stay in ``data_json`` under the slug and are
silently dropped by the next edit (Refs #356). A hard delete is therefore refused
while a record holds data under the slug; ``is_active = False`` is the alternative.
"""

from django.db.models import ProtectedError
from django.db.models.signals import pre_delete
from django.dispatch import receiver
from django.utils.translation import gettext_lazy as _
from django.utils.translation import pgettext_lazy

from core.models import DocumentType, DocumentTypeField, FieldTemplate, KnowledgeArticleRevision


@receiver(pre_delete, sender=FieldTemplate)
def protect_fieldtemplate_with_data(sender, instance, origin=None, **kwargs):
    """Refuse to delete a field template while records hold values under its slug.

    Checked are all carriers of dynamic data (``DYNAMIC_DATA_MODELS``: persons,
    cases, events, episodes and work items, Refs #3357) and the revisions of
    knowledge articles, each within the template's facility and including
    records in the trash. The refusal names the kinds of records that hold a
    value, never a record, a value or a number.

    Only deletions started on the template itself are checked:

    * ``instance.delete()``: ``origin is instance``
    * ``FieldTemplate.objects.filter(...).delete()``: ``origin`` is a queryset
      of ``FieldTemplate``

    Cascades, such as the deletion of the facility, pass unchecked: they remove
    the records holding the values as well, so no data is orphaned.
    """
    if not _is_direct_fieldtemplate_delete(instance, origin):
        return

    if not instance.slug:
        return

    from core.services.dynamic_records import DYNAMIC_DATA_MODELS
    from core.services.knowledge_schema import FIELD_TYPES, PROTECTED_KNOWLEDGE_SCHEMA

    if (
        instance.slug in FIELD_TYPES
        and instance.document_type_fields.filter(document_type__entity_type=DocumentType.EntityType.KNOWLEDGE).exists()
    ):
        raise ProtectedError(PROTECTED_KNOWLEDGE_SCHEMA, [instance])

    kinds = {model: model._meta.verbose_name_plural for model in DYNAMIC_DATA_MODELS}
    kinds[KnowledgeArticleRevision] = pgettext_lazy("plural", "Wissensartikel")
    affected = [
        str(kind)
        for model, kind in kinds.items()
        if model.objects.for_facility(instance.facility_id).filter(data_json__has_key=instance.slug).exists()
    ]
    if affected:
        raise ProtectedError(
            _(
                "Feldvorlage „%(name)s“ kann nicht gelöscht werden, weil noch Daten unter dem Slug „%(slug)s“ "
                "gespeichert sind. Betroffen: %(kinds)s. Stattdessen können Sie die Feldvorlage deaktivieren."
            )
            % {"name": instance.name, "slug": instance.slug, "kinds": ", ".join(affected)},
            [instance],
        )


def _is_direct_fieldtemplate_delete(instance, origin):
    """Whether the deletion was started on the field template itself."""
    if origin is None:
        # Nothing known about the origin, e.g. a signal sent by hand: check to be safe.
        return True
    if origin is instance:
        return True
    origin_model = getattr(origin, "model", None)
    return origin_model is FieldTemplate


@receiver(pre_delete, sender=DocumentTypeField)
def protect_knowledge_assignment(sender, instance, origin=None, **kwargs):
    if (origin is instance or getattr(origin, "model", None) is DocumentTypeField) and (
        instance.document_type.entity_type == DocumentType.EntityType.KNOWLEDGE
    ):
        from core.services.knowledge import article_assignment_has_values
        from core.services.knowledge_schema import FIELD_TYPES, PROTECTED_KNOWLEDGE_SCHEMA

        if instance.field_template.slug in FIELD_TYPES:
            raise ProtectedError(PROTECTED_KNOWLEDGE_SCHEMA, [instance])
        if article_assignment_has_values(instance.document_type, instance.field_template.slug):
            raise ProtectedError(
                _("Diese Feldvorlage enthält gespeicherte Artikelwerte."),
                [instance],
            )
