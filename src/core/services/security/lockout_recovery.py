"""Token-basierte Lockout-Recovery (Refs #869, Variante B2; Single-Use Refs #1273).

Eigener kurzlebiger Token (`TimestampSigner`, TTL 30 Minuten) — kein neues
DB-Modell. Der Token traegt die User-PK **und** einen Anker auf den juengsten
LOGIN_FAILED-Eintrag zum Erstellungszeitpunkt. Damit ist er **einmalig**
nutzbar: Sobald die Entsperrung erfolgt ist (oder der Account anderweitig
entsperrt wurde), existiert ein LOGIN_UNLOCK, der neuer ist als der gebundene
Fehlversuch — ein Replay des Links im 30-Min-Fenster wird dann abgewiesen
(Refs #1273).

Der Token-Flow setzt ausschliesslich einen LOGIN_UNLOCK-AuditLog, keine
Passwort-Aenderung. Wird das Passwort zwischen Versand und Klick geaendert,
ist das egal. Bleibt der Account nach dem Entsperren weiterhin gesperrt (z.B.
weil zwischenzeitlich neue LOGIN_FAILED-Eintraege entstanden sind), greift die
Sperre ab dem Klick-Zeitpunkt wieder normal.
"""

from __future__ import annotations

import uuid

from django.core.signing import BadSignature, SignatureExpired, TimestampSigner
from django.db import transaction

from core.models import AuditLog, User
from core.services.audit.filters import IS_FAILED_ATTEMPT
from core.services.security.login_lockout import unlock
from core.services.system import rls_bypass_for_read
from core.signals.audit import _set_session_vars

_SALT = "lockout-recovery.v1"
_MAX_AGE_SECONDS = 30 * 60  # 30 Minuten


def _latest_failed_anchor(user) -> str:
    """ID (als UUID-String) des juengsten LOGIN_FAILED-Eintrags, oder "".

    ``AuditLog.id`` ist eine UUID — der Anker wird als kanonischer UUID-String
    transportiert. (Frueher als ``int(uuid)`` round-getrippt: lief dank Djangos
    ``UUIDField``-Int-Coercion, brach aber den Typecheck und war verschleiert.)
    """
    # Like the lockout check, find failed logins wherever they were written: a
    # demoted system account has them in the system chain (Refs #3316).
    with rls_bypass_for_read():
        anchor = (
            AuditLog.objects.filter(IS_FAILED_ATTEMPT, user=user, action=AuditLog.Action.LOGIN_FAILED)
            .order_by("-timestamp", "-id")
            .values_list("id", flat=True)
            .first()
        )
    return str(anchor) if anchor is not None else ""


def build_recovery_token(user) -> str:
    """Erzeugt einen signierten, einmalig nutzbaren Token.

    Payload ``<user.pk>:<anchor>``, wobei ``anchor`` die UUID des juengsten
    LOGIN_FAILED-Eintrags zum Erstellungszeitpunkt referenziert (leer, wenn
    keiner existiert). Siehe :func:`verify_recovery_token` fuer die
    Einmal-Nutzungs-Pruefung.
    """
    signer = TimestampSigner(salt=_SALT)
    return signer.sign(f"{user.pk}:{_latest_failed_anchor(user)}")


def verify_recovery_token(token: str) -> User | None:
    """Validiert Signatur, TTL **und** Einmal-Nutzung.

    Der Token ist an den juengsten Fehlversuch zum Erstellungszeitpunkt
    gebunden. Existiert bereits ein LOGIN_UNLOCK, der neuer ist als dieser
    Fehlversuch (durch eine vorherige Nutzung desselben Links **oder** eine
    andere Entsperrung), gilt der Token als verbraucht und wird abgewiesen
    (Refs #1273).

    A system account is never locked, so its link unlocks nothing and is
    refused like a used one (Refs #3330).

    Returns:
        Den User bei gueltigem, noch nicht verbrauchtem Token, sonst ``None``.
    """
    if not token:
        return None
    signer = TimestampSigner(salt=_SALT)
    try:
        payload = signer.unsign(token, max_age=_MAX_AGE_SECONDS)
    except (BadSignature, SignatureExpired):
        return None

    pk_str, sep, anchor_str = payload.partition(":")
    if not sep:
        return None  # Alt-Token ohne Anker -> nicht (mehr) vertrauenswuerdig.
    try:
        # One query for every account, whether it has a facility or not.
        user = User.objects.select_related("facility").get(pk=int(pk_str), is_active=True)
    except (User.DoesNotExist, ValueError):
        return None

    # Anonymous recovery requests start without a facility context; the unlock
    # is written in the one of the account (Refs #2111).
    _set_session_vars(getattr(user, "facility", None), is_super_admin=False)

    anchor_ts = None
    # Leer = kein Anker; "0" = Legacy-Token (alte int-Kodierung) -> als kein
    # vertrauenswuerdiger Anker behandeln und ueber den LOGIN_UNLOCK-Check
    # absichern.
    if anchor_str and anchor_str != "0":
        try:
            anchor_pk = uuid.UUID(anchor_str)
        except ValueError:
            return None  # Malformer Anker -> Token nicht vertrauenswuerdig.
        with rls_bypass_for_read():
            anchor_ts = (
                AuditLog.objects.filter(pk=anchor_pk, user=user, action=AuditLog.Action.LOGIN_FAILED)
                .values_list("timestamp", flat=True)
                .first()
            )
        if anchor_ts is None:
            return None  # Anker verschwunden/fremd -> Token nicht vertrauenswuerdig.

    with rls_bypass_for_read():
        last_unlock_ts = (
            AuditLog.objects.filter(user=user, action=AuditLog.Action.LOGIN_UNLOCK)
            .order_by("-timestamp")
            .values_list("timestamp", flat=True)
            .first()
        )
    # Verbraucht, sobald seit dem gebundenen Fehlversuch (bzw. ueberhaupt, wenn
    # keiner gebunden ist) eine Entsperrung stattgefunden hat.
    if last_unlock_ts is not None and (anchor_ts is None or last_unlock_ts > anchor_ts):
        return None
    # Last, after the queries every other account causes as well: an earlier
    # refusal would show in the response time (Refs #3330).
    if user.is_super_admin:
        return None
    return user


@transaction.atomic
def consume_recovery_token(token: str, *, ip_address: str | None) -> User | None:
    """Validiert und verbraucht einen Recovery-Token unter dem User-Lock.

    Der erste Check loest die signierte User-PK auf. Nach dem Zeilenlock wird
    die Einmal-Nutzung erneut geprueft, damit ein wartender paralleler Aufruf
    den LOGIN_UNLOCK des Gewinners sieht und keinen zweiten Audit-Eintrag
    erzeugt (Refs #2111).
    """
    user = verify_recovery_token(token)
    if user is None:
        return None

    # Not the key lock: an audit entry naming the account needs a key share
    # lock on it at commit while it holds its chain lock (Refs #3359). Two
    # uses of the link still wait for each other here.
    try:
        locked_user = User.objects.select_for_update(no_key=True).get(pk=user.pk, facility=user.facility)
    except User.DoesNotExist:
        return None

    # Nach dem Lock den Zielkontext explizit erneut setzen, bevor der Anker
    # unter der Sperre re-validiert und anschließend der Unlock geschrieben wird.
    _set_session_vars(getattr(locked_user, "facility", None), is_super_admin=False)
    if verify_recovery_token(token) is None:
        return None

    unlock(
        locked_user,
        unlocked_by=None,
        ip_address=ip_address,
        trigger="recovery_token",
    )
    return locked_user
