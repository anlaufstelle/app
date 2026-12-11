"""Organization and facility."""

import uuid

from django.db import models
from django.utils.translation import gettext_lazy as _


class Organization(models.Model):
    """Parent organization that operates one or more facilities."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=200, verbose_name=_("Name"))
    created_at = models.DateTimeField(auto_now_add=True, verbose_name=_("Erstellt am"))

    class Meta:
        verbose_name = _("Organisation")
        verbose_name_plural = _("Organisationen")
        ordering = ["name"]

    def __str__(self):
        return self.name


class Facility(models.Model):
    """Individual facility within an organization."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        related_name="facilities",
        verbose_name=_("Organisation"),
    )
    # Refs #2068 (a): global eindeutig, nicht je Organisation. Vier
    # Management-Kommandos adressieren die Einrichtung ueber ``--facility
    # <name>`` und schlagen dabei ohne Organisations-Kontext nach:
    # ``generate_dsgvo_package`` per ``.get(name=…)`` (waere bei einem
    # Doppelnamen mit ``MultipleObjectsReturned`` abgestuerzt),
    # ``enforce_retention``, ``detect_breaches`` und
    # ``create_statistics_snapshots`` per ``.filter(name=…)`` — die haetten
    # still ALLE Treffer verarbeitet, also auch die nicht gemeinte Einrichtung.
    # Ein je-Organisation-UNIQUE heilte keines der vier.
    name = models.CharField(max_length=200, unique=True, verbose_name=_("Name"))
    description = models.TextField(blank=True, verbose_name=_("Beschreibung"))
    is_active = models.BooleanField(default=True, verbose_name=_("Aktiv"))
    # Database triggers order committed changes to the quick-exit state (Refs #3098).
    quick_exit_revision = models.BigIntegerField(default=0, editable=False)
    created_at = models.DateTimeField(auto_now_add=True, verbose_name=_("Erstellt am"))

    class Meta:
        verbose_name = _("Einrichtung")
        verbose_name_plural = _("Einrichtungen")
        ordering = ["name"]

    def __str__(self):
        return self.name
