"""Encrypted, personal list definitions; contents are read only through the service."""

import uuid

from django.conf import settings
from django.db import models
from django.utils.translation import gettext_lazy as _

from core.models.managers import FacilityScopedManager


class SavedListFilter(models.Model):
    class ListKind(models.TextChoices):
        EVENTS = "events", _("Kontakte")
        CLIENTS = "clients", _("Personen")
        CASES = "cases", _("Fälle")
        FIELD_TEMPLATES = "field_templates", _("Feldvorlagen")
        KNOWLEDGE = "knowledge", _("Redaktion")

    objects = FacilityScopedManager()
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="saved_list_filters")
    facility = models.ForeignKey("core.Facility", on_delete=models.CASCADE, related_name="saved_list_filters")
    list_kind = models.CharField(max_length=20, choices=ListKind.choices)
    is_view = models.BooleanField(default=False)
    is_default = models.BooleanField(default=False, db_default=False)
    is_pinned = models.BooleanField(default=False, db_default=False)
    is_dashboard_pinned = models.BooleanField(default=False, db_default=False)
    name_encrypted = models.JSONField()
    definition_encrypted = models.JSONField()
    revision = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["created_at", "pk"]
        indexes = [models.Index(fields=["facility", "owner", "list_kind"], name="saved_filter_owner_list")]
        constraints = [
            models.UniqueConstraint(
                fields=["facility", "owner", "list_kind"],
                condition=models.Q(is_default=True),
                name="saved_filter_one_default",
            ),
            models.CheckConstraint(
                condition=models.Q(is_default=False) | models.Q(is_view=True), name="saved_default_is_view"
            ),
            models.CheckConstraint(
                condition=models.Q(is_pinned=False) | models.Q(list_kind="knowledge", is_view=False),
                name="saved_pin_is_editorial_filter",
            ),
        ]

    def __str__(self):
        return f"SavedListFilter {self.pk}"
