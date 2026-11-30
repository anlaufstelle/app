"""Facility-specific report presentation preferences."""

from django.db import models
from django.utils.translation import gettext_lazy as _

from core.models.managers import FacilityScopedManager


class ReportDisplaySetting(models.Model):
    class Presentation(models.TextChoices):
        TABLE = "table", _("Tabelle")
        BAR = "bar", _("Balkendiagramm")

    objects = FacilityScopedManager()

    facility = models.ForeignKey("core.Facility", on_delete=models.CASCADE)
    report_slug = models.SlugField(max_length=100)
    is_visible = models.BooleanField(default=True)
    # A columns-only preference does not opt the card into custom ordering.
    sort_order = models.PositiveIntegerField(null=True)
    # ``[{"key": ..., "shown": bool}, ...]`` in the chosen order, empty for all
    # columns; keys missing here are columns added later and get appended.
    columns = models.JSONField(default=list)
    presentation = models.CharField(max_length=10, choices=Presentation.choices, default=Presentation.TABLE)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["facility", "report_slug"], name="unique_facility_report_display"),
        ]
