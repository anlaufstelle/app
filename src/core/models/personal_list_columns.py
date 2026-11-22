"""One personal column order per account, facility and list."""

import uuid

from django.conf import settings
from django.db import models

from core.models.managers import FacilityScopedManager


class PersonalListColumns(models.Model):
    objects = FacilityScopedManager()
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="list_column_preferences"
    )
    facility = models.ForeignKey(
        "core.Facility", on_delete=models.CASCADE, null=True, related_name="list_column_preferences"
    )
    list_kind = models.CharField(max_length=20)
    columns = models.JSONField(default=list)
    linked_columns = models.JSONField(null=True, blank=True)
    layout = models.JSONField(default=dict, blank=True)
    revision = models.PositiveIntegerField(default=1)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["facility", "owner", "list_kind"], nulls_distinct=False, name="unique_personal_list_columns"
            )
        ]
