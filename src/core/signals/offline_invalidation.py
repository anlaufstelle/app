"""Offline-Cache-Invalidierung bei Rechteentzug (F-03, Refs #1110).

Security-Review 2026-06-14 (Abschnitt 5.2): Eine Rollen-Herabstufung, ein
Sensitivity-Entzug (= Rollen-Herabstufung, da Notizen nur Staff+ sehen) oder
eine Account-Deaktivierung invalidieren ein bereits offline genommenes Bundle
NICHT. Der client-seitige AES-GCM-Schlüssel bleibt ableitbar, solange der
``offline_key_salt`` des Users unverändert ist, und die laufende Session kann
den Salt-Endpoint weiter bedienen. Damit überdauert verschlüsselter
Klartext-Cache (bis TTL/Idle) den Rechteentzug — online würde der Filter
sofort greifen, offline nicht.

Dieses Modul koppelt zwei server-seitige Mechanismen an die relevante
User-Mutation, sanktioniert durch Audit-Blocker #3:

1. **Salt-Rotation** — ``offline_key_salt`` wird geleert, exakt wie beim
   Passwortwechsel (``core/views/auth.py`` -> ``CustomPasswordChangeView``).
   Der nächste Salt-Fetch generiert lazily einen neuen Salt
   (``User.ensure_offline_key_salt``); der mit dem ALTEN Salt abgeleitete
   Schlüssel kann den IndexedDB-Chiffretext nicht mehr entschlüsseln ->
   Auto-Discard (``src/static/js/offline-store.js``).
2. **Session-Flush** — alle DB-Sessions des Users werden gelöscht. Ohne das
   könnte die laufende, noch gültige Session den (alten) Schlüssel
   weiterverwenden und über ``OfflineKeySaltView`` (``LoginRequiredMixin``)
   den frisch rotierten Salt sofort wieder nachladen — die Rotation liefe
   ins Leere und der Account bliebe trotz Entzug aktiv.

Triggers (conservative): every change of the role (each can take something away,
and a promotion needs freshly loaded data anyway), the deactivation, and every
change of the facility, also into no facility and out of none (Refs #3361). The
copies on the device belong to the old facility, and entries that were not sent
yet would be stored in the new one.

The comparison uses its own attribute of the instance, independent of the
``_audit_old_*`` attributes in ``core/signals/audit.py``, so that both receivers
stay separate.

Refs #1965: Beide Mechanismen selbst liegen seit dem Zusammenziehen des
Credential-Lifecycles in :mod:`core.services.security.credentials` — dieses
Modul haelt nur noch die Signal-Verdrahtung und den benannten Einstieg
:func:`revoke_offline_access`.
"""

from __future__ import annotations

from django.db.models.signals import post_save, pre_save
from django.dispatch import receiver

from core.models import User
from core.services.security.credentials import RevocationReason, revoke_credentials
from core.signals._stored_account import values_to_overwrite


@receiver(pre_save, sender=User, dispatch_uid="offline_invalidation_capture_old")
def _capture_old_privilege_state(sender, instance, update_fields=None, **kwargs):
    """Keep the stored role, active state and facility for the comparison in ``post_save``.

    A column this ``save()`` does not write is missing (Refs #3356). That is
    not the same as ``None``, which is an account without a facility.
    """
    instance._offline_inval_old = values_to_overwrite(instance, ("role", "is_active", "facility"), update_fields)


@receiver(post_save, sender=User, dispatch_uid="offline_invalidation_on_revoke")
def _invalidate_offline_cache_on_revoke(sender, instance, created, **kwargs):
    """End the offline access and the sessions once if role or facility change or the account is deactivated."""
    if created:
        return

    old = getattr(instance, "_offline_inval_old", {})
    role_changed = "role" in old and old["role"] != instance.role
    facility_changed = "facility" in old and old["facility"] != instance.facility_id
    deactivated = old.get("is_active") is True and instance.is_active is False

    if not (role_changed or facility_changed or deactivated):
        return

    # This writes the account after the audit row of the change, against the
    # order "accounts before audit rows": ``User.save`` holds the row since
    # before the comparison, so the write takes no new lock (Refs #3359, #3356).
    revoke_offline_access(instance)


def revoke_offline_access(user) -> None:
    """Entwerte den Offline-Zugang eines Users: Salt rotieren + Sessions flushen.

    Einstieg des Signal-Pfads in den zentralen Credential-Lifecycle
    (:func:`core.services.security.credentials.revoke_credentials`, Refs #1965).
    Die Mechanik selbst — Salt-Rotation, Session-Flush samt DoS-Deckel — liegt
    seit #1965 dort, weil drei ihrer vier Ausloeser Views sind und eine zweite
    Wahrheit im Signal-Modul genau die Teilmengen-Drift erzeugte, die #1965
    aufgeloest hat. Beide Schritte gehoeren weiterhin zusammen: die
    Salt-Rotation allein liefe ins Leere, solange eine noch gueltige Session
    ueber ``OfflineKeySaltView`` den frisch rotierten Salt sofort nachladen
    koennte.

    Bewusst OHNE eigene Audit-Zeile: Rollenwechsel und Deaktivierung schreiben
    ueber ``core/signals/audit.py`` bereits ``USER_ROLE_CHANGED`` bzw.
    ``USER_DEACTIVATED``. A change of the facility is a ``CONFIG_UPDATE`` of the
    administration, the only place that makes it (Refs #3361).
    """
    revoke_credentials(user, reason=RevocationReason.PRIVILEGE_REVOKED)
