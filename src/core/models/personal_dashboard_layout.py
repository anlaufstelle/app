"""Ordered dashboard widgets for one account in one scope."""

import uuid

from django.conf import settings
from django.db import models

from core.models.managers import FacilityScopedManager


class PersonalDashboardLayout(models.Model):
    objects = FacilityScopedManager()
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="dashboard_layouts")
    facility = models.ForeignKey("core.Facility", on_delete=models.CASCADE, null=True, related_name="dashboard_layouts")
    widgets = models.JSONField(default=list, blank=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["facility", "owner"], nulls_distinct=False, name="unique_personal_dashboard_layout"
            )
        ]
