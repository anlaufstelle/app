"""Server-held revoke list for delivered offline bundles (Refs #1760).

An offline bundle already transferred to a device
(:mod:`core.services.system.offline`) holds up to ``BUNDLE_TTL_SECONDS``
(48 h) of plain text in the browser's IndexedDB — pseudonym, notes, case
titles, event data. Until #1760 **no** signal invalidated this copy when the
person was anonymised on the server:

* the existing revalidation (``revalidateCachedClient`` in
  ``offline-store.js``) purges only on 401/404/410 — an anonymised person
  still exists and returns **200** with an anonymised bundle, and
* that 200 does NOT overwrite the local plain text while unsynced changes
  for the person are pending (``"skipped"`` branch).

This table is the **positive** counterpart: it names per person what the
device must delete, whatever the bundle endpoint answers for this person.

**No plain text.** An entry carries only the facility scope, the (former)
client UUID and the timestamp. A pseudonym or a reason would be new personal
data that survives the anonymisation — exactly what #1760 prevents.
``client_pk`` is deliberately **not** a ``ForeignKey``: the entry must be able
to outlive the row it points to and must not inherit a cascade.

Distinct from :func:`core.signals.offline_invalidation.revoke_offline_access`:
that channel invalidates the offline access of **one user** completely (salt
rotation + session flush, on role change or deactivation; an account lock
revokes nothing, Refs #3232). This table covers the opposite axis — **one
person**, but on every device of every user of the facility. A salt rotation
would be the wrong tool for that: it would invalidate the whole offline copy
of every staff member of the facility.
"""

from uuid import uuid4

from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from core.models.managers import FacilityScopedManager


class OfflineClientRevocation(models.Model):
    """Ein Widerruf: „diese Person darf offline nicht fortbestehen"."""

    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    facility = models.ForeignKey(
        "core.Facility",
        on_delete=models.CASCADE,
        related_name="offline_client_revocations",
        verbose_name=_("Einrichtung"),
    )
    # Kein FK (siehe Modul-Docstring): die (ehemalige) Personen-UUID als opaker
    # Bezeichner. Der Client gleicht sie gegen seinen IndexedDB-Bestand ab.
    client_pk = models.UUIDField(verbose_name=_("Personen-ID"))
    # ``default`` statt ``auto_now_add``: der Upsert in
    # ``revoke_offline_client_bundles`` frischt den Zeitstempel bewusst auf, was
    # ``auto_now_add`` nicht zulaesst (nur beim INSERT).
    revoked_at = models.DateTimeField(default=timezone.now, verbose_name=_("Widerrufen am"))

    objects = FacilityScopedManager()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["facility", "client_pk"],
                name="unique_facility_offline_client_revocation",
            ),
        ]
        indexes = [
            # Traegt sowohl die Abhol-Abfrage (Facility + Fenster) als auch den
            # Prune (Facility + Cutoff).
            models.Index(fields=["facility", "revoked_at"]),
        ]
        ordering = ["-revoked_at"]
        verbose_name = _("Offline-Widerruf")
        verbose_name_plural = _("Offline-Widerrufe")

    def __str__(self):
        return f"OfflineClientRevocation({self.client_pk})"
