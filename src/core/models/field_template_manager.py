"""Reject bulk changes that bypass option validation or encryption cleanup."""

from django.core.exceptions import ValidationError
from django.db.models import Q
from django.utils.translation import gettext_lazy as _

from core.models.managers import FacilityScopedManager, FacilityScopedQuerySet


def _reject_unsafe_bulk_write(fields):
    if "is_searchable" in fields:
        raise ValidationError(
            {
                "is_searchable": _(
                    "Suchänderungen über Massenschreibwege sind nicht zulässig. "
                    "Bitte die Feldvorlage einzeln speichern, damit der Suchindex aktualisiert wird."
                )
            }
        )
    if "is_encrypted" in fields:
        raise ValidationError(
            {"is_encrypted": "Encryption changes through bulk writes are not allowed. Use FieldTemplate.save()."}
        )
    if "options_json" in fields:
        raise ValidationError(
            {
                "options_json": _(
                    "Optionsänderungen über update, bulk_update oder Upsert sind nicht zulässig. "
                    "Bitte die Feldvorlage einzeln speichern, damit verwendete Slugs geprüft werden."
                )
            }
        )


class FieldTemplateQuerySet(FacilityScopedQuerySet):
    """Reject option and encryption mutations that require instance saves.

    This guards supported ORM writes, not raw SQL or concurrent reference writes.
    """

    def matching_name_or_slug(self, query):
        """Templates whose name or slug contains ``query``, ignoring case (Refs #3188)."""
        return self.filter(Q(name__icontains=query) | Q(slug__icontains=query))

    def update(self, **kwargs):
        from core.services.knowledge_schema import PROTECTED_FIELDS, PROTECTED_KNOWLEDGE_SCHEMA

        _reject_unsafe_bulk_write(kwargs)
        if (
            PROTECTED_FIELDS.intersection(kwargs)
            and self.filter(document_type_fields__document_type__entity_type="knowledge").exists()
        ):
            raise ValidationError(PROTECTED_KNOWLEDGE_SCHEMA)
        return super().update(**kwargs)

    def bulk_update(self, objs, fields, batch_size=None):
        fields = tuple(fields)
        _reject_unsafe_bulk_write(fields)
        return super().bulk_update(objs, fields, batch_size=batch_size)

    def bulk_create(
        self,
        objs,
        batch_size=None,
        ignore_conflicts=False,
        update_conflicts=False,
        update_fields=None,
        unique_fields=None,
    ):
        if update_fields is not None:
            update_fields = tuple(update_fields)
        if update_conflicts:
            _reject_unsafe_bulk_write(update_fields or ())
        return super().bulk_create(
            objs,
            batch_size=batch_size,
            ignore_conflicts=ignore_conflicts,
            update_conflicts=update_conflicts,
            update_fields=update_fields,
            unique_fields=unique_fields,
        )


class FieldTemplateManager(FacilityScopedManager):
    """Expose the guarded queryset without changing facility scoping."""

    def get_queryset(self):
        return FieldTemplateQuerySet(self.model, using=self._db, hints=self._hints)
