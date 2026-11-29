"""Facility-specific report card preferences."""

from django.db import models

from core.models.managers import FacilityScopedManager


class ReportDisplaySetting(models.Model):
    objects = FacilityScopedManager()

    facility = models.ForeignKey("core.Facility", on_delete=models.CASCADE)
    report_slug = models.SlugField(max_length=100)
    is_visible = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["facility", "report_slug"], name="unique_facility_report_display"),
        ]
