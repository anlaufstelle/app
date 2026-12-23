"""Central credential lifecycle (Refs #1965).

Three paths end with a new password: password change
(``CustomPasswordChangeView``), self-service reset
(``CustomPasswordResetConfirmView``) and invite setup (``InviteConfirmView``).
A fourth one (privilege revocation) invalidates access without a password. A
login against a locked account revokes nothing (Refs #3232). On the command
line ``manage.py changepassword`` sets the password of any account (Refs #3356).
Until #1965 each path carried its own subset of side effects in the body of
its ``form_valid``: the change rotated the ``offline_key_salt``, cleared the
sudo window and resolved the forced change; reset and invite lifted the lock
and resolved the forced change but left salt and sudo window alone. Which
effect was missing where could only be seen by comparing the bodies, so an
omission looked like a decision.

:func:`revoke_credentials` is the only entry point. The three paths with a new
password reach it through :func:`set_own_password` and the command through
:func:`set_password_from_command_line`; both store the password in the same
transaction (Refs #3356). The differences between the paths remain,
they have domain reasons, but they now stand as ONE explained effect matrix
(:data:`REVOCATION_EFFECTS`) in one place instead of by chance in four.

Corrected premise: old sessions die on the auth hash anyway
===========================================================

A recurring review finding claims that reset and invite let old sessions run
on. That is **wrong** and should not be reported as a gap again: Django checks
the session auth hash in ``django.contrib.auth.get_user()`` on EVERY request
(``constant_time_compare`` against ``user.get_session_auth_hash()``, derived
from the password hash). The required ``AuthenticationMiddleware`` is active
(``settings/base.py``), and ``User`` inherits from ``AbstractUser``. A new
password therefore invalidates every old session on its next request, even
without a session flush. The salt endpoint ``OfflineKeySaltView`` hangs on
``LoginRequiredMixin`` and is closed for a dead session as well.

Two deliberate non-extensions follow (#1965, decision points):

* **No hard salt rotation on reset/invite.** The offline key is
  ``PBKDF2(password, salt)``; a new password invalidates it regardless of the
  salt, the old IndexedDB ciphertext becomes unreadable anyway and is
  discarded on the next login. The remaining benefit of a rotation is a reset
  to the SAME password; the cost is the immediately lost offline cache of a
  still open tab of the same person. The password change keeps rotating,
  because there the own session deliberately survives via
  ``update_session_auth_hash``.
* **No session flush on reset/invite.** Redundant for security (see above),
  but costs a scan over ALL active sessions (Django's DB backend has no user
  index). The flush stays reserved for privilege revocation, where the session
  does NOT die on the password.

Why here and not in ``signals/offline_invalidation``
====================================================

Until #1965 the mechanics (salt rotation, session flush including the DoS cap)
lived in the signal module although three of its four triggers are views. They
now live in the service layer; ``core.signals.offline_invalidation.revoke_offline_access``
remains the entry of the signal path and calls into this module. The import
direction is thus clearly ``signals -> services`` (no cycle).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from enum import StrEnum

from django.conf import settings
from django.contrib.auth import password_validation
from django.contrib.auth.hashers import make_password
from django.contrib.sessions.models import Session
from django.db import transaction
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from core.models import AuditLog, User
from core.services.audit import audit_event, log_audit_event
from core.services.fk_locks import fk_lock_targets, lock_fk_targets
from core.services.security.login_lockout import unlock
from core.services.security.sudo_mode import clear_sudo
from core.signals.audit import _set_session_vars, get_client_ip

logger = logging.getLogger(__name__)

# R18 (Refs #1476/#1666): Obergrenze fuer den Session-Scan in
# :func:`flush_user_sessions`. Djangos DB-Session-Backend traegt keinen
# queryable User-Index — der User haengt nur im signierten ``session_data``.
# Der Flush muss daher jede nicht-abgelaufene Session dekodieren. Ohne Deckel
# ist das O(alle aktiven Sessions) je Revocation (DoS-Flaeche, wenn ein
# Angreifer viele anonyme Sessions erzeugt). Der Default liegt weit ueber dem
# realistischen Bestand (Pilot < 30 User); wird er ueberschritten, wird das
# laut geloggt (Salt-Rotation entwertet den Offline-Schluessel ohnehin global;
# der ungeflushte Rest laeuft bei Inaktivitaet ab — aktiv genutzte Sessions
# erneuern sich seit #1858, enden aber spaetestens am absoluten
# Sitzungs-Maximum aus #1868 [Default 12 h ab Login]. Das Zeitfenster des
# Rests ist damit wieder nach oben begrenzt; siehe docs/security-notes.md).
_SESSION_SCAN_CAP_DEFAULT = 10000
_SESSION_SCAN_CHUNK = 2000


class RevocationReason(StrEnum):
    """Ausloeser eines Credential-Widerrufs — zugleich der Slug im Audit-Detail."""

    # Die ``noqa: S105`` sind Fehlalarme des Bandit-Regelsatzes: das
    # sind Ausloeser-Slugs fuer das Audit-Detail, kein Passwort-Material.
    PASSWORD_CHANGE = "password_change"  # noqa: S105
    PASSWORD_RESET = "password_reset"  # noqa: S105
    INVITE_SETUP = "invite_setup"
    CLI_PASSWORD_RESET = "cli_password_reset"  # noqa: S105
    PRIVILEGE_REVOKED = "privilege_revoked"


@dataclass(frozen=True)
class RevocationEffects:
    """Was ein Ausloeser bewirkt. Sechs Achsen, je Ausloeser einmal entschieden."""

    #: ``offline_key_salt`` leeren — entwertet den client-seitig abgeleiteten
    #: AES-GCM-Schluessel der Offline-Ablage global.
    rotate_offline_salt: bool
    #: Alle DB-Sessions des Users loeschen (teuer, s. Scan-Deckel).
    flush_sessions: bool
    #: Sudo-Fenster der HANDELNDEN Session leeren (braucht ``request``).
    clear_sudo_window: bool
    #: ``must_change_password`` aufloesen.
    reset_forced_change: bool
    #: ``LOGIN_UNLOCK`` schreiben, damit ein aktiver Lockout endet.
    lift_lockout: bool
    #: Eigene ``CREDENTIALS_REVOKED``-Zeile schreiben.
    write_audit: bool


#: Die Wirkungs-Matrix — die einzige Wahrheit darueber, was ein Ausloeser tut.
#:
#: The three password paths share everything except the salt rotation (reason
#: in the module docstring). The revocation path rotates and flushes but takes nothing
#: from the password area: no password changes there, and resolving a forced
#: change or lifting a lock would simply be wrong. It writes its own audit trail
#: (``USER_ROLE_CHANGED`` / ``USER_DEACTIVATED`` via ``signals/audit.py``); a
#: second row would describe the same event twice.
#:
#: The command line only leaves its entry, like a reset by the administration
#: (``admin_password_reset``): the new password ends sessions and offline key by
#: itself. The person did not choose it, so a forced change stays, and a lock is
#: lifted by ``manage.py unlock`` (Refs #3356).
REVOCATION_EFFECTS: dict[RevocationReason, RevocationEffects] = {
    RevocationReason.PASSWORD_CHANGE: RevocationEffects(
        rotate_offline_salt=True,
        flush_sessions=False,
        clear_sudo_window=True,
        reset_forced_change=True,
        lift_lockout=False,
        write_audit=True,
    ),
    RevocationReason.PASSWORD_RESET: RevocationEffects(
        rotate_offline_salt=False,
        flush_sessions=False,
        clear_sudo_window=True,
        reset_forced_change=True,
        lift_lockout=True,
        write_audit=True,
    ),
    RevocationReason.INVITE_SETUP: RevocationEffects(
        rotate_offline_salt=False,
        flush_sessions=False,
        clear_sudo_window=True,
        reset_forced_change=True,
        lift_lockout=True,
        write_audit=True,
    ),
    RevocationReason.CLI_PASSWORD_RESET: RevocationEffects(
        rotate_offline_salt=False,
        flush_sessions=False,
        clear_sudo_window=False,
        reset_forced_change=False,
        lift_lockout=False,
        write_audit=True,
    ),
    RevocationReason.PRIVILEGE_REVOKED: RevocationEffects(
        rotate_offline_salt=True,
        flush_sessions=True,
        clear_sudo_window=False,
        reset_forced_change=False,
        lift_lockout=False,
        write_audit=False,
    ),
}


@sensitive_variables("password")
def set_own_password(account, password, *, reason, request, proof_holds) -> User | None:
    """Store the password a person chose for the own account and revoke the old one (Refs #3356).

    Meanwhile the administration may have deactivated the account, moved it or
    replaced its password. So ``proof_holds`` decides on the locked account
    whether the person may still set a password: the link is unspent, or the
    session is still signed in. Returns the stored account, or ``None`` without
    any change if the account is inactive or gone or the proof does not hold
    any more.
    """
    return _store_new_password(
        account,
        password,
        reason=reason,
        request=request,
        accepts=lambda current: current.is_active and proof_holds(current),
    )


@sensitive_variables("password")
def set_password_from_command_line(account, password) -> User | None:
    """Store the password an operator typed for *account* and revoke the old one (Refs #3356).

    A deactivated account gets it as well, like from Django's command and from
    the administration. It stays deactivated, so the password opens nothing
    until somebody activates the account. Returns ``None`` if the account is
    gone.
    """
    return _store_new_password(
        account, password, reason=RevocationReason.CLI_PASSWORD_RESET, request=None, accepts=lambda current: True
    )


@sensitive_variables("password", "new_hash")
def _store_new_password(account, password, *, reason, request, accepts) -> User | None:
    """Replace the password of the account as it is now, if ``accepts`` agrees.

    ``account`` is as old as the request or the question of the command, and
    checking and hashing passwords takes long. So the row is read again under
    its lock.

    Only the password column is written here. Django's password forms and its
    command save the whole row as it was read, which takes back every change
    made since. Password, revocation and audit entry are stored together or not
    at all.

    Lock order: the account, the facility row, the chain lock. The audit entry
    needs the facility row only at commit, but then behind the chain lock, for
    which a change of the facility waits while it holds the row (Refs #3359).
    """
    # Slow on purpose, so not under the lock.
    new_hash = make_password(password)
    with transaction.atomic():
        # Not the key lock, see ``mfa_change_transaction``.
        locked = User.objects.select_for_update(no_key=True).filter(pk=account.pk).first()
        if locked is None or not accepts(locked):
            return None
        lock_fk_targets(fk_lock_targets(AuditLog, {"facility_id": locked.facility_id}))
        # The entry goes to the chain of the account as it is now. The context
        # of the request is the one of the account as the request began, and a
        # command has none.
        _set_session_vars(locked.facility, is_super_admin=locked.is_super_admin)
        locked.password = new_hash
        locked.save(update_fields=["password"])
        password_validation.password_changed(password, locked)
        revoke_credentials(locked, reason=reason, request=request)
    return locked


def revoke_credentials(user, *, reason, request=None) -> None:
    """Widerrufe alles, was am bisherigen Passwort des Users hing.

    ``reason`` ist ein :class:`RevocationReason` (oder dessen Slug) und
    entscheidet ueber :data:`REVOCATION_EFFECTS`, welche Achsen greifen — die
    Aufrufer wissen nur, WARUM sie rufen, nicht WAS das ausloest.

    ``request`` ist optional: er wird fuer das Sudo-Fenster (das in der
    handelnden Session liegt) und fuer die IP der Audit-Zeile gebraucht. Ohne
    Request laeuft der Widerruf durch, das Sudo-Fenster bleibt dann
    unberuehrt — im Service-/CLI-Kontext gibt es keins.

    Ein unbekannter ``reason`` scheitert laut (``ValueError``): eine stille
    Voreinstellung waere die Rueckkehr zu genau dem Zustand, den #1965
    aufgeloest hat.
    """
    grund = RevocationReason(reason)
    effects = REVOCATION_EFFECTS[grund]

    if effects.rotate_offline_salt:
        rotate_offline_salt(user)
    if effects.flush_sessions:
        flush_user_sessions(user)
    if effects.clear_sudo_window and request is not None:
        # I8 (Refs #1376): Ein neues Passwort entwertet die alte Re-Auth. Ohne
        # das bliebe eine bereits erreichte Sudo-Session (z.B. per gestohlenem
        # Session-Cookie vor dem Wechsel) trotz neuem Passwort gueltig.
        clear_sudo(request)
    if effects.reset_forced_change and getattr(user, "must_change_password", False):
        # Refs #1969: Wer sein Passwort gerade selbst gesetzt hat, darf nicht
        # beim ersten Login sofort wieder auf ``/password-change/`` landen.
        user.must_change_password = False
        user.save(update_fields=["must_change_password"])
    if effects.lift_lockout:
        # Refs #869: Ein abgeschlossener Reset ist ein starker Vertrauensanker
        # (bewiesene E-Mail-Kontrolle + selbst gewaehltes Passwort) und hebt
        # einen aktiven Lockout auf. Der Slug haelt fest, ueber welchen der
        # beiden Token-Wege das geschah.
        #
        # Refs #2121: Die Quell-IP stand hier fest auf ``None``, obwohl der
        # ``request`` vorliegt — dieselbe Luecke, die #2111 an den
        # Recovery-Token- und Backup-Code-Wegen geschlossen hat. Der
        # LOGIN_UNLOCK-Eintrag verlor damit genau das Merkmal, das die Frage
        # „von wo kam die Entsperrung" beantwortet. ``get_client_ip`` loest sie
        # spoofing-resistent ueber ``TRUSTED_PROXY_HOPS`` auf und liefert fuer
        # den request-losen Service-/CLI-Kontext weiterhin ``None``.
        #
        # Der Unlock schreibt ueber den request-losen ``audit_event``-Helper —
        # fuer den anonymen Reset-/Invite-Request muessen die RLS-GUCs vorher
        # auf den Ziel-Kontext stehen (siehe Helper-Docstring).
        _sync_rls_context_for_anonymous_request(user, request)
        unlock(user, unlocked_by=None, ip_address=get_client_ip(request), trigger=str(grund))
    if effects.write_audit:
        _write_audit(user, grund, request)


def _sync_rls_context_for_anonymous_request(user, request) -> None:
    """Setzt die RLS-Session-GUCs auf den Ziel-User, wenn der Request anonym ist.

    Reset und Invite laufen ohne Login: ``FacilityScopeMiddleware`` hat
    ``app.current_facility_id``/``app.is_super_admin`` fuer den anonymen
    Request auf ``''`` gestellt. ``unlock`` schreibt LOGIN_UNLOCK ueber den
    request-losen Helper ``audit_event``, der — anders als ``log_audit_event``
    (Security R3) — keinen GUC-Sync kennt. Unter der NOBYPASSRLS-App-Rolle
    verletzte der INSERT damit die WITH-CHECK-Policy (Migration 0085), und zwar
    NACH dem bereits gespeicherten Passwort: 500er statt Weiterleitung, weder
    Unlock- noch CREDENTIALS_REVOKED-Zeile, ein aktiver Lockout blieb trotz
    Reset bestehen (Refs #2391). Dasselbe Muster setzt
    ``consume_recovery_token`` vor seinem Unlock (Refs #2111).

    Authentifizierte Requests (Passwortwechsel) bleiben unberuehrt: dort tragen
    die GUCs bereits den Kontext der handelnden Person, und ein Umschalten auf
    den Ziel-User waere fuer eine super_admin-Session ein Kontextverlust. Ohne
    Request (Service-/CLI-Kontext) gibt es keine Middleware-Vorbelegung zu
    korrigieren — dort verantwortet der Aufrufer den DB-Kontext selbst.
    """
    if request is None:
        return
    request_user = getattr(request, "user", None)
    if request_user is not None and getattr(request_user, "is_authenticated", False):
        return
    _set_session_vars(
        getattr(user, "facility", None),
        is_super_admin=bool(getattr(user, "is_super_admin", False)),
    )


def _write_audit(user, reason: RevocationReason, request) -> None:
    """Rechenschaftszeile ueber den Credential-Wechsel (Art. 5 Abs. 2 DSGVO).

    Mit Request laeuft der Write ueber :func:`log_audit_event` — der Helper
    synct fuer die anonymen Reset-/Invite-Requests zusaetzlich die
    RLS-Session-GUCs auf den Ziel-Kontext (Security R3), was der request-lose
    Helper nicht kann. Das ``detail`` traegt nur den festen Grund-Slug: keine
    Kennung, kein Passwort-Material, kein Freitext. Es steht in beiden Zweigen
    literal am Aufruf (statt einmal in einer Variablen), damit der statische
    Inventar-Guard ``TestAuditDetailKeyInventory`` (Refs #1944) den Schluessel
    sieht — ohne Ausführung des Schreibpunkts.
    """
    facility = getattr(user, "audit_facility", None)
    if request is not None:
        log_audit_event(
            request,
            AuditLog.Action.CREDENTIALS_REVOKED,
            target_obj=user,
            detail={"reason": str(reason)},
            user=user,
            actor=request.user if getattr(request.user, "is_authenticated", False) else None,
            facility=facility,
        )
    else:
        audit_event(
            AuditLog.Action.CREDENTIALS_REVOKED,
            user=user,
            facility=facility,
            target_obj=user,
            detail={"reason": str(reason)},
        )


def rotate_offline_salt(user) -> None:
    """Leere ``offline_key_salt`` per Queryset-Update.

    Bewusst ``QuerySet.update()`` statt ``save()``: der Aufruf feuert KEINE
    Signale und kann deshalb aus dem ``post_save``-Receiver des Rechteentzugs
    heraus laufen, ohne sich selbst erneut auszuloesen. Der naechste
    Salt-Fetch erzeugt lazily einen neuen Salt
    (``User.ensure_offline_key_salt``); der mit dem ALTEN Salt abgeleitete
    Schluessel kann den IndexedDB-Chiffretext nicht mehr entschluesseln ->
    Auto-Discard (``src/static/js/offline-store.js``).
    """
    if not user.offline_key_salt:
        return
    User.objects.filter(pk=user.pk).update(offline_key_salt="")
    # Lokale Instanz konsistent halten, damit ein nachfolgender Zugriff in
    # derselben Transaktion nicht den alten Wert sieht.
    user.offline_key_salt = ""


def flush_user_sessions(user) -> None:
    """Loesche alle (noch gueltigen) DB-Sessions, die auf diesen User zeigen.

    Django-Default-Session-Backend ist DB-backed; eine Session bindet den User
    ueber ``_auth_user_id`` im dekodierten Payload. Wir scannen nur die noch
    nicht abgelaufenen Sessions (abgelaufene tragen ohnehin keinen lebenden
    Schluessel mehr und werden vom taeglichen ``clearsessions``-Job des
    Cron-Sidecars getilgt).

    R18 (Refs #1476/#1666): Der Scan ist begrenzt — nur die zwei benoetigten
    Spalten (``.only``), gestreamt (``.iterator``) statt materialisiert, und
    hart gedeckelt (``OFFLINE_REVOCATION_SESSION_SCAN_LIMIT``). Wird der Deckel
    erreicht, wird laut geloggt und abgebrochen; die bereits gerotierte Salt
    entwertet den Offline-Schluessel global. Ein etwaiger ungeflushter
    Session-Rest laeuft seit #1858 bei Inaktivitaet ab — aktiv genutzte
    Sessions erneuern sich, enden aber spaetestens am absoluten
    Sitzungs-Maximum (#1868, Default 12 h ab Login).
    """
    user_id = str(user.pk)
    cap = getattr(settings, "OFFLINE_REVOCATION_SESSION_SCAN_LIMIT", _SESSION_SCAN_CAP_DEFAULT)
    stale_keys = []
    capped = False
    qs = (
        Session.objects.filter(expire_date__gte=timezone.now())
        .only("session_key", "session_data")
        .iterator(chunk_size=_SESSION_SCAN_CHUNK)
    )
    for scanned, session in enumerate(qs):
        if scanned >= cap:
            capped = True
            break
        if session.get_decoded().get("_auth_user_id") == user_id:
            stale_keys.append(session.session_key)
    if stale_keys:
        Session.objects.filter(session_key__in=stale_keys).delete()
        logger.info(
            "Offline-Invalidierung: %d Session(s) für User %s geflusht.",
            len(stale_keys),
            user.pk,
        )
    if capped:
        logger.error(
            "Offline-Invalidierung: Session-Scan-Obergrenze (%d) für User %s erreicht — "
            "Rest nicht geflusht (Salt ist rotiert; Rest läuft bei Inaktivität ab, spätestens am "
            "absoluten Sitzungs-Maximum, Refs #1858/#1868).",
            cap,
            user.pk,
        )
