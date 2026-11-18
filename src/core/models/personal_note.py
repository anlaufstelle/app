"""PersonalNote — privater Notizblock je Konto und Einrichtung (Refs #2935)."""

import uuid

from django.conf import settings
from django.db import models

from core.models.managers import FacilityScopedManager


class PersonalNote(models.Model):
    """Der eine Markdown-Schmierzettel eines Kontos.

    ``body`` traegt das Marker-Dict von ``encrypt_field`` wie
    ``ShiftHandoverNote.note`` (ADR-041); ver- und entschluesselt wird nur in
    :mod:`core.services.personal_notes`. Kein Personenbezug im Schema, aber
    der Freitext kann Personen nennen — und hat in dieser Ausbaustufe weder
    Loeschfrist noch Art.-15-Export (bewusst offene Luecke, siehe #2935).

    Die Eindeutigkeit je (``facility``, ``owner``) ist die einzige Stelle, die
    ein spaeterer Ausbau auf mehrere Dokumente loesen muss.
    """

    objects = FacilityScopedManager()

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    facility = models.ForeignKey("core.Facility", on_delete=models.CASCADE, related_name="personal_notes")
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="personal_notes")
    body = models.JSONField()
    revision = models.PositiveIntegerField(default=1)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["facility", "owner"], name="unique_personal_note_owner")]

    def __str__(self):
        # Nie den Text (Refs #1751).
        return f"PersonalNote {self.pk}"
