"""Breach-Detection-Service fuer DSGVO Art. 33/34 (Refs #685).

Heuristik-basierte Detection: scannt den AuditLog nach Mustern, die auf
einen Datenschutzvorfall hindeuten, und schreibt fuer jedes Finding
einen ``AuditLog.Action.SECURITY_VIOLATION``-Eintrag plus optionalen
Webhook-Aufruf. Das Ops-Runbook beschreibt den manuellen 72h-Prozess
zur Aufsichtsbehoerde — der Code kann ihn nicht ersetzen, aber er
sichert die Detection-Spur.

Heuristiken (mit per-Setting konfigurierbaren Schwellen). Die per-User- und
facility-weiten Heuristiken laufen jeweils ueber ZWEI Fenster: das kurze
``BREACH_DETECTION_WINDOW_MINUTES``-Fenster (Default 60 min) und ein
sekundaeres Langzeitfenster ``BREACH_DETECTION_LONG_WINDOW_MINUTES`` (Default
24h) mit hoeheren Schwellen gegen low-and-slow-Muster (Refs #1368). Pro Subjekt
entsteht hoechstens EIN Finding je ``kind`` (kurzes Fenster hat Vorrang), damit
die Dedup sauber bleibt.

1. **Failed-Login-Burst** — mehr als ``BREACH_FAILED_LOGIN_THRESHOLD``
   ``LOGIN_FAILED``-Eintraege fuer denselben (bekannten) User. Heuristik fuer
   Brute-Force-Versuche, die durch das Login-Lockout schluepfen.

2. **Mass-Export** — mehr als ``BREACH_EXPORT_THRESHOLD`` ``EXPORT``-
   Eintraege durch denselben User. Heuristik fuer Insider-Datendiebstahl.

3. **Mass-Delete** — mehr als ``BREACH_DELETE_THRESHOLD`` ``DELETE``-
   Eintraege facility-weit. Heuristik fuer Account-Kompromittierung mit
   Schadens-Absicht.

4. **Mass-Client-Destruction** (Refs #1368) — mehr als
   ``BREACH_CLIENT_DESTRUCTION_THRESHOLD`` ``CLIENT_SOFT_DELETED`` /
   ``CLIENT_ANONYMIZED`` / ``DELETION_APPROVED``-Eintraege facility-weit. Diese
   schreiben KEIN ``Action.DELETE`` und blieben fuer (3) unsichtbar.

5. **Distributed-Login-Attack** (Refs #1372) — Fehlversuche gegen EINEN Account
   von mehr als ``BREACH_DISTRIBUTED_LOGIN_IP_THRESHOLD`` distinkten Quell-IPs
   (Victim-Lockout-/Distributed-Bruteforce-Signatur, Monitor-only).

6. **MFA-Failure-Burst** (Refs #2033) — mehr als
   ``BREACH_MFA_FAILURE_THRESHOLD`` ``MFA_FAILED``/``WEBAUTHN_FAILED``-Eintraege
   fuer denselben (bekannten) User. Szenario A7: Wer bereits eine
   Passwort-Session gestohlen hat, raet den zweiten Faktor — eine andere und
   ernstere Angreifer-Position als (1), daher eigene, niedrigere Schwelle.

7. **Anonymous-Login-Bursts** (Refs #1368, installationsweit) — Bursts gegen
   UNBEKANNTE Usernames (``user IS NULL``): pro Quell-IP
   (``BREACH_ANON_LOGIN_IP_THRESHOLD``) und Gesamtvolumen
   (``BREACH_ANON_LOGIN_TOTAL_THRESHOLD``). Diese Eintraege haben weder User-
   noch Facility-Zuordnung und sind daher fuer (1)-(6) unsichtbar; sie werden
   ueber ``run_system_detections`` erfasst und facility-los protokolliert.

Deduplikation: Vor dem Anlegen eines neuen SECURITY_VIOLATION-Eintrags
prueft die Funktion, ob fuer denselben Tatbestand (Action-Subtype +
betroffener Subject + 24h-Fenster) bereits ein Eintrag existiert.

Sign-in alarms about a known account (1, 5, 6 and the system account alarm)
are decided under the account's lock (Refs #3316). A scan only names
candidates, read without regard to the account's role or facility, so a
change during the run hides none. Under the lock the account as it is then
decides which scope counts which of its rows; the burst is counted there
from the rows as they are, and the alarm goes to that scope with that count,
whichever scan named the candidate. The windows of that count start where
those of the first one did (``as_of`` of the finding): waiting for a lock
costs no row (Refs #3360). One such alarm per kind and account
stands for 24 hours, in whichever chain it was recorded; its count is not
rewritten when the rows change.

Webhook delivery (Refs #2719, #3316): one rule for every chain. A webhook is
sent after the commit of its alarm. Every attempt appends its own audit row,
written under the RLS context of the alarm's chain. A stored alarm that no
attempt delivered stays open for 24 hours, whether an attempt failed or none
was made, and the next scan of its chain sends it, without a second
SECURITY_VIOLATION row. An alarm gets one attempt per run. A failed attempt
turns ``detect_breaches`` red.

Failures (Refs #3360): outside a transaction of its caller, every detector of
a run commits its alarms on its own, also for a single facility. A failing
detector or facility stops neither the other steps nor the delivery of the
stored alarms; the run then ends with its first error. After a lost
connection it goes on with a new one. Inside an outer transaction the first
error ends the run at once, because PostgreSQL accepts no further statement
there.
"""

from __future__ import annotations

import http.client
import ipaddress
import json
import logging
import socket
import traceback
import urllib.error
import urllib.request
from contextlib import contextmanager
from datetime import timedelta
from functools import partial
from urllib.parse import urlparse

from django.conf import settings
from django.db import Error, connection, transaction
from django.db.models import Count, Q
from django.utils import timezone

from core.models import AuditLog
from core.services.audit import audit_event, audit_security_violation
from core.services.audit.chain import lock_chains
from core.services.audit.filters import IS_FAILED_ATTEMPT

logger = logging.getLogger(__name__)

# Refs #2719: delivery state of a finding's webhook lives in its own append-only
# row (the finding row stays untouched). It reuses the breach scan action and is
# told apart by ``detail.category``; ``target_id`` points at the finding row.
WEBHOOK_DELIVERY_CATEGORY = "breach_webhook_delivery"
WEBHOOK_DELIVERED = "delivered"
WEBHOOK_FAILED = "failed"


class WebhookURLRejectedError(ValueError):
    """A validation failure with a fixed reason safe for logs and audit rows."""

    def __init__(self, message: str, *, reason: str) -> None:
        super().__init__(message)
        self.reason = reason


def _validate_webhook_url(url: str) -> str:
    """Refs #772 — SSRF-Schutz fuer ``BREACH_NOTIFICATION_WEBHOOK_URL``.

    Gibt bei Erfolg die aufgeloeste, oeffentlich-routbare IP als String zurueck
    — diese wird in ``_post_webhook`` gepinnt, damit zwischen Pruefung und
    Verbindungsaufbau kein DNS-Rebinding stattfinden kann (A5.2, Refs #1016).

    Wirft ``ValueError``, wenn:

    - Schema nicht ``https`` ist (kein ``http``, ``file``, ``gopher``, ``ftp``);
    - der Hostname nicht aufloesbar ist;
    - die aufgeloeste IP nicht oeffentlich-routbar ist (``not is_global``):
      Cloud-Metadata ``169.254.169.254``, RFC1918, ``127.0.0.0/8``, multicast,
      reserved und CGNAT ``100.64.0.0/10`` (RFC 6598).

    Die DNS-Aufloesung kostet ~50 ms, schliesst aber genau die SSRF-Wege,
    die die operatorseitige URL-Konfiguration sonst offen liesse.
    """
    try:
        parsed = urlparse(url)
    except ValueError as exc:
        raise WebhookURLRejectedError("Malformed webhook URL.", reason="address") from exc
    if parsed.scheme != "https":
        raise WebhookURLRejectedError(f"Webhook scheme {parsed.scheme!r} not allowed (https only).", reason="scheme")
    if not parsed.hostname:
        raise WebhookURLRejectedError(f"Webhook URL has no hostname: {url!r}", reason="hostname")
    try:
        ip = ipaddress.ip_address(socket.gethostbyname(parsed.hostname))
    except (socket.gaierror, ValueError) as exc:
        raise WebhookURLRejectedError(f"Webhook host unresolvable: {parsed.hostname!r}", reason="unresolvable") from exc
    # A5.3 (Refs #1024 / #1016): nur oeffentlich-routbare Ziele zulassen.
    # ``not is_global`` deckt RFC1918, loopback, link-local, multicast, reserved
    # UND CGNAT (100.64.0.0/10, RFC 6598) ab — letzteres liess die fruehere
    # Einzel-Flag-Kette durch.
    if not ip.is_global:
        raise WebhookURLRejectedError(
            f"Webhook target {ip} is not globally routable — refused (SSRF).", reason="not_global"
        )
    return str(ip)


def _get_threshold(name: str, default: int) -> int:
    return int(getattr(settings, name, default))


def _window_cutoff(minutes: int, now=None):
    return (now or timezone.now()) - timedelta(minutes=minutes)


def _finding(kind: str, user_id, count: int, threshold: int, window_minutes: int, **extra) -> dict:
    finding = {
        "kind": kind,
        "user_id": user_id,
        "count": count,
        "threshold": threshold,
        "window_minutes": window_minutes,
    }
    finding.update(extra)
    return finding


def _classify_windowed(
    *,
    kind: str,
    user_id,
    short_count: int,
    long_count: int,
    short_threshold: int,
    long_threshold: int,
    short_minutes: int,
    long_minutes: int,
    as_of=None,
) -> dict | None:
    """Ein Finding pro Subjekt: das kurze Fenster hat Vorrang, sonst greift das
    sekundaere Langzeitfenster (Refs #1368 — low-and-slow unter der 60-min-
    Schwelle). Nie zwei Findings desselben ``kind`` fuers selbe Subjekt, damit die
    24h-Dedup (kind, user) sauber bleibt und kein Doppelalarm entsteht."""
    if short_count >= short_threshold:
        return _finding(kind, user_id, short_count, short_threshold, short_minutes, as_of=as_of)
    if long_count >= long_threshold:
        return _finding(kind, user_id, long_count, long_threshold, long_minutes, as_of=as_of)
    return None


def _sign_in_scope(facility, *, candidates=False):
    """Sign-in rows of one facility's accounts, or of system accounts (Refs #3316).

    For the final count under lock, each row belongs to exactly one scope.
    The system scope counts a system account's rows
    wherever they were written, and the system chain's rows of an account
    without a facility. A facility counts the rows in its chain and the
    system chain's rows of its other accounts, such as those an account
    wrote as a system account before it was demoted; it never counts a
    system account's rows, nor rows in another facility's chain.

    Candidates may overlap. A full scan includes system accounts in the
    facility step so their alarms need not wait for the system step. The
    latter covers all chains regardless of role to catch accounts that
    changed role or facility during the scan.
    """
    from core.models import User

    if candidates and facility is None:
        return AuditLog.objects.filter(IS_FAILED_ATTEMPT, user__isnull=False)
    if facility is None:
        return AuditLog.objects.filter(
            IS_FAILED_ATTEMPT,
            Q(user__role=User.Role.SUPER_ADMIN)
            | Q(facility__isnull=True, user__isnull=False, user__facility__isnull=True),
        )
    own_rows = Q(facility=facility) | Q(facility__isnull=True, user__facility=facility)
    rows = AuditLog.objects.filter(IS_FAILED_ATTEMPT, own_rows)
    return rows if candidates else rows.exclude(user__role=User.Role.SUPER_ADMIN)


def _detect_user_action_burst(
    facility, *, action, kind, short_threshold, long_threshold, sign_in=False, user=None, candidates=False, now=None
) -> list[dict]:
    """Pro-(bekanntem-)User-Burst einer Action ueber zwei Fenster (kurz + Langzeit).

    One aggregate query counts both windows, each with its own cutoff: the
    configured short window can be longer than the long one (Refs #3360).

    ``action`` ist ein einzelner Wert **oder** eine Menge von Werten, die
    zusammen EINE Signatur bilden (Refs #2033: ``MFA_FAILED`` und
    ``WEBAUTHN_FAILED`` sind derselbe Angriff auf den zweiten Faktor und
    duerfen nicht in zwei Halb-Zaehler zerfallen, die beide unter der Schwelle
    bleiben). ``AuditLog.Action``-Werte sind ``str``, daher genuegt die
    ``isinstance``-Weiche.

    ``sign_in`` selects the rows by :func:`_sign_in_scope` instead of the
    facility's chain, ``candidates`` its candidate rows; ``user`` counts that
    one account only. The windows reach back from ``now``; the finding names
    that time as ``as_of``, for the count under the lock (Refs #3360)."""
    actions = (action,) if isinstance(action, str) else tuple(action)
    short_minutes = _get_threshold("BREACH_DETECTION_WINDOW_MINUTES", 60)
    long_minutes = _get_threshold("BREACH_DETECTION_LONG_WINDOW_MINUTES", 1440)
    now = now or timezone.now()
    short_cutoff = _window_cutoff(short_minutes, now)
    long_cutoff = _window_cutoff(long_minutes, now)
    scope = _sign_in_scope(facility, candidates=candidates) if sign_in else AuditLog.objects.filter(facility=facility)
    if user is not None:
        scope = scope.filter(user=user)
    rows = (
        scope.filter(
            action__in=actions,
            timestamp__gte=min(short_cutoff, long_cutoff),
        )
        .values("user")
        .annotate(
            long_c=Count("id", filter=Q(timestamp__gte=long_cutoff)),
            short_c=Count("id", filter=Q(timestamp__gte=short_cutoff)),
        )
    )
    findings = []
    for row in rows:
        if row["user"] is None:
            continue  # unbekannte Usernames erfasst detect_anonymous_login_bursts
        finding = _classify_windowed(
            kind=kind,
            user_id=row["user"],
            short_count=row["short_c"],
            long_count=row["long_c"],
            short_threshold=short_threshold,
            long_threshold=long_threshold,
            short_minutes=short_minutes,
            long_minutes=long_minutes,
            as_of=now,
        )
        if finding is not None:
            findings.append(finding)
    return findings


# Category prefix of audit rows that record a decision on a retention proposal.
RETENTION_PROPOSAL_CATEGORY_PREFIX = "retention_proposal_"


def _detect_facility_action_burst(
    facility, *, actions, kind, short_threshold, long_threshold, exclude=None, now=None
) -> list[dict]:
    """Facility-wide burst of a set of actions over two windows (short and long).

    ``exclude`` is an optional ``Q`` of rows that carry one of ``actions`` but
    do not count towards the burst."""
    short_minutes = _get_threshold("BREACH_DETECTION_WINDOW_MINUTES", 60)
    long_minutes = _get_threshold("BREACH_DETECTION_LONG_WINDOW_MINUTES", 1440)
    now = now or timezone.now()
    short_cutoff = _window_cutoff(short_minutes, now)
    long_cutoff = _window_cutoff(long_minutes, now)
    rows = AuditLog.objects.filter(
        facility=facility,
        action__in=actions,
        timestamp__gte=min(short_cutoff, long_cutoff),
    )
    if exclude is not None:
        rows = rows.exclude(exclude)
    agg = rows.aggregate(
        long_c=Count("id", filter=Q(timestamp__gte=long_cutoff)),
        short_c=Count("id", filter=Q(timestamp__gte=short_cutoff)),
    )
    finding = _classify_windowed(
        kind=kind,
        user_id=None,  # facility-weit
        short_count=agg["short_c"] or 0,
        long_count=agg["long_c"] or 0,
        short_threshold=short_threshold,
        long_threshold=long_threshold,
        short_minutes=short_minutes,
        long_minutes=long_minutes,
        as_of=now,
    )
    return [finding] if finding is not None else []


def detect_failed_login_burst(facility, *, user=None, candidates=False, now=None) -> list[dict]:
    """Mehr als N failed-Login-Versuche pro (bekanntem) User im Fenster.

    Zwei Fenster (kurz + sekundaeres Langzeitfenster gegen low-and-slow,
    Refs #1368). ``user IS NULL`` (unbekannte Usernames) faellt hier bewusst
    raus — diese Bursts erfasst ``detect_anonymous_login_bursts``."""
    return _detect_user_action_burst(
        facility,
        action=AuditLog.Action.LOGIN_FAILED,
        kind="failed_login_burst",
        short_threshold=_get_threshold("BREACH_FAILED_LOGIN_THRESHOLD", 20),
        long_threshold=_get_threshold("BREACH_FAILED_LOGIN_THRESHOLD_LONG", 60),
        sign_in=True,
        user=user,
        candidates=candidates,
        now=now,
    )


def detect_mfa_failure_burst(facility, *, user=None, candidates=False, now=None) -> list[dict]:
    """Fehlversuche am ZWEITEN Faktor pro (bekanntem) User im Fenster (Refs #2033).

    Szenario A7: Wer bereits eine Passwort-Session gestohlen hat, steht nicht
    mehr vor dem Login-Formular, sondern vor der TOTP-/Passkey-Abfrage. Dort
    schuetzte bisher nur der 5/m-Ratelimit — geduldiges Raten ueber Wochen
    hinterliess ausschliesslich ``MFA_FAILED``-Zeilen, die keine der sechs
    Heuristiken zaehlte; im Dashboard blieb es still.

    Bewusst eine EIGENE Signatur statt einer Erweiterung von
    ``detect_failed_login_burst``: jene beschreibt einen Angreifer *ohne*
    gueltiges Passwort. Wer hier zaehlt, hat den ersten Faktor bereits — das
    ist die deutlich ernstere Position und darf nicht unter derselben Schwelle
    und demselben ``kind`` verschwinden.

    ``MFA_FAILED`` und ``WEBAUTHN_FAILED`` zaehlen GEMEINSAM: beides ist ein
    Fehlschlag am zweiten Faktor, und getrennte Zaehler liessen sich trivial
    unterlaufen, indem ein Angreifer zwischen beiden Verfahren wechselt.

    Die Schwelle liegt bewusst unter der der Login-Fehlversuche (Default 10
    statt 20 im Stundenfenster): OTP-Fehler sind per Design selten — wer den
    Code hat, tippt ihn nicht zehnmal falsch. Eine hoehere Schwelle machte die
    Signatur im Login-Rauschen unsichtbar.

    Monitor-only wie ``detect_distributed_login_attack``: der Treffer warnt
    (``SECURITY_VIOLATION`` + optionaler Webhook), er sperrt nichts. Eine
    Tippfehler-Serie einer echten Nutzerin erzeugt damit hoechstens einen
    pruefbaren Alarm, nie einen Aussperr-Effekt — siehe ops-runbook § 6.5b.
    """
    return _detect_user_action_burst(
        facility,
        action=(AuditLog.Action.MFA_FAILED, AuditLog.Action.WEBAUTHN_FAILED),
        kind="mfa_failure_burst",
        short_threshold=_get_threshold("BREACH_MFA_FAILURE_THRESHOLD", 10),
        long_threshold=_get_threshold("BREACH_MFA_FAILURE_THRESHOLD_LONG", 30),
        sign_in=True,
        user=user,
        candidates=candidates,
        now=now,
    )


def detect_mass_export(facility, *, now=None) -> list[dict]:
    """Mehr als N EXPORT-Aktionen pro User im Fenster (kurz + Langzeit)."""
    return _detect_user_action_burst(
        facility,
        action=AuditLog.Action.EXPORT,
        kind="mass_export",
        short_threshold=_get_threshold("BREACH_EXPORT_THRESHOLD", 10),
        long_threshold=_get_threshold("BREACH_EXPORT_THRESHOLD_LONG", 30),
        now=now,
    )


def detect_mass_delete(facility, *, now=None) -> list[dict]:
    """More than N DELETE actions facility-wide within a window (short and long).

    Decisions on retention proposals (approve, reject, defer, reactivate,
    discarded approvals) are written as ``DELETE`` with a category starting
    with ``retention_proposal_``. They remove no data and do not count; the
    deletions they lead to are recorded by the retention run itself."""
    return _detect_facility_action_burst(
        facility,
        actions=(AuditLog.Action.DELETE,),
        # has_key keeps rows without a category: a bare NOT LIKE on a missing
        # JSON key is NULL and would silently drop every real deletion.
        exclude=Q(detail__has_key="category", detail__category__startswith=RETENTION_PROPOSAL_CATEGORY_PREFIX),
        kind="mass_delete",
        short_threshold=_get_threshold("BREACH_DELETE_THRESHOLD", 50),
        long_threshold=_get_threshold("BREACH_DELETE_THRESHOLD_LONG", 150),
        now=now,
    )


def detect_mass_client_destruction(facility, *, now=None) -> list[dict]:
    """Massen-Client-Destruktion facility-weit (Refs #1368).

    Zaehlt ``CLIENT_SOFT_DELETED`` (Papierkorb), ``CLIENT_ANONYMIZED`` und
    ``DELETION_APPROVED`` gemeinsam — diese schreiben KEIN ``Action.DELETE`` und
    blieben daher fuer ``detect_mass_delete`` unsichtbar. Eigene, niedrigere
    Schwelle, weil gezieltes Vernichten von Personendaten schwerer wiegt als
    generische Loeschungen (kurz + Langzeit-Fenster).

    ``CLIENT_MERGED`` (Refs #1876, ADR-045) zaehlt bewusst NICHT mit: der
    Merge-Soft-Delete der Quelle schreibt weder ``CLIENT_SOFT_DELETED`` noch
    ``DELETION_APPROVED`` — die Daten wandern zum Ziel, statt vernichtet zu
    werden, und eine Aufraeum-Kampagne ueber Alt-Duplikate ist kein
    Breach-Signal. Die spaetere Tilgung des Tombstones laeuft regulaer als
    ``CLIENT_ANONYMIZED`` in diesen Zaehler."""
    return _detect_facility_action_burst(
        facility,
        actions=(
            AuditLog.Action.CLIENT_SOFT_DELETED,
            AuditLog.Action.CLIENT_ANONYMIZED,
            AuditLog.Action.DELETION_APPROVED,
        ),
        kind="mass_client_destruction",
        short_threshold=_get_threshold("BREACH_CLIENT_DESTRUCTION_THRESHOLD", 20),
        long_threshold=_get_threshold("BREACH_CLIENT_DESTRUCTION_THRESHOLD_LONG", 60),
        now=now,
    )


def detect_distributed_login_attack(facility, *, user=None, candidates=False, now=None) -> list[dict]:
    """Fehlversuche gegen EINEN Account von VIELEN distinkten Quell-IPs (Refs #1372).

    Victim-Lockout-/Distributed-Bruteforce-Signatur: der bewusst beibehaltene
    10/h-Username-Ratelimit (Anti-Botnet, #598) wird NICHT verschaerft, aber die
    Signatur wird als Monitor-only-Alarm sichtbar gemacht. Gezaehlt wird die
    Anzahl distinkter Quell-IPs pro (bekanntem) User im Fenster."""
    ip_threshold = _get_threshold("BREACH_DISTRIBUTED_LOGIN_IP_THRESHOLD", 10)
    minutes = _get_threshold("BREACH_DETECTION_WINDOW_MINUTES", 60)
    now = now or timezone.now()
    scope = _sign_in_scope(facility, candidates=candidates)
    if user is not None:
        scope = scope.filter(user=user)
    rows = (
        scope.filter(
            action=AuditLog.Action.LOGIN_FAILED,
            timestamp__gte=_window_cutoff(minutes, now),
        )
        .values("user")
        .annotate(distinct_ips=Count("ip_address", distinct=True))
        .filter(distinct_ips__gte=ip_threshold)
    )
    findings = []
    for row in rows:
        if row["user"] is None:
            continue
        findings.append(
            _finding("distributed_login_attack", row["user"], row["distinct_ips"], ip_threshold, minutes, as_of=now)
        )
    return findings


def detect_super_admin_login_bursts(user=None, *, candidates=False, now=None) -> list[dict]:
    """Find ten failures in fifteen minutes against known system admins.

    Like the other sign-in heuristics, the account's current role decides:
    failures still in a facility chain (written before the deploy or before a
    promotion) count as well (Refs #3316). ``candidates`` reads every known
    account's failures instead, whatever its role.
    """
    from core.models import User
    from core.services.security.login_lockout import LOCKOUT_THRESHOLD, LOCKOUT_WINDOW

    now = now or timezone.now()
    base = _sign_in_scope(None, candidates=candidates).filter(
        action=AuditLog.Action.LOGIN_FAILED,
        timestamp__gte=now - LOCKOUT_WINDOW,
    )
    if not candidates:
        base = base.filter(user__role=User.Role.SUPER_ADMIN)
    if user is not None:
        base = base.filter(user=user)
    return [
        _finding("super_admin_bruteforce", row["user"], row["count"], LOCKOUT_THRESHOLD, 15, as_of=now)
        for row in base.values("user").annotate(count=Count("id")).filter(count__gte=LOCKOUT_THRESHOLD)
    ]


def record_super_admin_login_alarm(user):
    """Serialize immediate alarms per account; never sleep or call a webhook."""
    from core.models import User

    if not user.is_super_admin:
        return
    with transaction.atomic():
        # Keep FK KEY SHARE checks compatible with alarm serialization;
        # otherwise a concurrent audit insert can deadlock on the chain lock.
        # Refs #2527.
        locked_user = User.objects.select_for_update(no_key=True).filter(pk=user.pk, role=User.Role.SUPER_ADMIN).first()
        if locked_user is None:
            return
        findings = detect_super_admin_login_bursts(locked_user)
        for finding in findings:
            record_system_finding(finding, notify=False)
        return findings[0]["count"] if findings else 0


def detect_anonymous_login_bursts(*, now=None) -> list[dict]:
    """Installationsweite Bursts fehlgeschlagener Logins gegen UNBEKANNTE
    Usernames (``user IS NULL``) — Credential-Stuffing/Enumeration (Refs #1368).

    Diese Eintraege haben weder User- noch Facility-Zuordnung
    (``on_user_login_failed`` schreibt ``facility=None`` fuer unbekannte
    Usernames) und sind daher fuer die per-Facility-Heuristiken unsichtbar.
    Zwei Signale im kurzen Fenster:

    - **pro Quell-IP** (``BREACH_ANON_LOGIN_IP_THRESHOLD``): klassisches
      Enumerieren von einer Herkunft.
    - **Gesamtvolumen** (``BREACH_ANON_LOGIN_TOTAL_THRESHOLD``): verteiltes
      Enumerieren, bei dem jede einzelne IP unter der per-IP-Schwelle bleibt.

    Facility-los; Findings werden ueber ``record_system_finding`` als
    ``facility=None``-SECURITY_VIOLATION protokolliert."""
    ip_threshold = _get_threshold("BREACH_ANON_LOGIN_IP_THRESHOLD", 20)
    total_threshold = _get_threshold("BREACH_ANON_LOGIN_TOTAL_THRESHOLD", 100)
    minutes = _get_threshold("BREACH_DETECTION_WINDOW_MINUTES", 60)
    now = now or timezone.now()
    # Exakt die ``on_user_login_failed``-Semantik fuer unbekannte Usernames:
    # weder User- NOCH Facility-Zuordnung. ``facility__isnull=True`` schliesst
    # facility-gescopte Zeilen aus, deren User spaeter geloescht wurde
    # (``on_delete=SET_NULL`` -> user=NULL bei gesetzter Facility) — die gehoeren
    # NICHT in den anonymen Burst.
    base = AuditLog.objects.filter(
        IS_FAILED_ATTEMPT,
        action=AuditLog.Action.LOGIN_FAILED,
        user__isnull=True,
        facility__isnull=True,
        timestamp__gte=_window_cutoff(minutes, now),
    )
    findings = []
    per_ip = (
        base.exclude(ip_address__isnull=True).values("ip_address").annotate(c=Count("id")).filter(c__gte=ip_threshold)
    )
    for row in per_ip:
        source_ip = row["ip_address"]
        findings.append(
            _finding("anonymous_login_burst", None, row["c"], ip_threshold, minutes, source_ip=source_ip, as_of=now)
        )
    total = base.count()
    if total >= total_threshold:
        findings.append(
            _finding("anonymous_login_flood", None, total, total_threshold, minutes, source_ip=None, as_of=now)
        )
    return findings


def _already_reported(facility, finding: dict) -> bool:
    """Pruefe, ob fuer dasselbe Finding in den letzten 24h schon ein
    SECURITY_VIOLATION-Eintrag steht — Deduplikation."""
    last_24h = timezone.now() - timedelta(hours=24)
    qs = AuditLog.objects.filter(
        facility=facility,
        action=AuditLog.Action.SECURITY_VIOLATION,
        timestamp__gte=last_24h,
    )
    if finding["user_id"] is not None:
        qs = qs.filter(user_id=finding["user_id"])
    return any((entry.detail or {}).get("kind") == finding["kind"] for entry in qs.iterator())


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """A5.2 (Refs #1024 / #1016): Redirects beim Webhook-POST nicht folgen.

    ``_validate_webhook_url`` prueft nur die initiale URL. Folgte urllib einem
    3xx-Redirect, koennte ein (kompromittierter/boesartiger) Webhook-Host auf
    eine interne Adresse (Cloud-Metadata, loopback) umleiten, die nie validiert
    wurde. ``redirect_request`` -> ``None`` unterbindet das Folgen; die
    3xx-Response wird stattdessen zurueckgegeben.
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """A5.2 (Refs #1016): verbindet den Socket zur in der Validierung
    aufgeloesten IP, fuehrt den TLS-Handshake aber gegen den Hostnamen (SNI +
    Zertifikatspruefung). So kann zwischen ``_validate_webhook_url`` und dem
    Connect kein DNS-Rebinding auf eine interne Adresse (Cloud-Metadata,
    loopback) erfolgen. Nur direkter Aufbau (Webhooks laufen ohne Proxy)."""

    def __init__(self, host, *, pinned_ip, **kwargs):
        super().__init__(host, **kwargs)
        self._pinned_ip = pinned_ip

    def connect(self):
        sock = socket.create_connection((self._pinned_ip, self.port), self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


class _PinnedHTTPSHandler(urllib.request.HTTPSHandler):
    """urllib-Handler, der jede HTTPS-Verbindung auf die validierte IP pinnt."""

    def __init__(self, pinned_ip: str):
        super().__init__()
        self._pinned_ip = pinned_ip

    def https_open(self, req):
        return self.do_open(self._build_connection, req, context=self._context)

    def _build_connection(self, host, **kwargs):
        return _PinnedHTTPSConnection(host, pinned_ip=self._pinned_ip, **kwargs)


def _post_webhook(payload: dict, *, error_details: dict | None = None) -> bool:
    """Send through the validated, pinned HTTPS connection without redirects.

    Expected URL and transport failures return False. Optional audit metadata
    contains the exception class and a fixed reason, never a URL or an exception message.
    Payload serialization stays outside the transport error boundary so that
    programming errors are not mistaken for delivery failures (Refs #2719).
    """
    url = getattr(settings, "BREACH_NOTIFICATION_WEBHOOK_URL", None)
    if not url:
        return False
    body = json.dumps(payload).encode("utf-8")
    try:
        pinned_ip = _validate_webhook_url(url)
        req = urllib.request.Request(  # noqa: S310 — validated public HTTPS target
            url,
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        # Pin the validated IP and reject redirects (Refs #1016).
        opener = urllib.request.build_opener(_NoRedirectHandler, _PinnedHTTPSHandler(pinned_ip))
        opener.open(req, timeout=5)  # noqa: S310 — validated URL + IP pin + no redirects
        return True
    except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError) as exc:
        error_class = type(exc).__name__
        reason = exc.reason if isinstance(exc, WebhookURLRejectedError) else "transport"
        logger.warning("breach_webhook_failed: %s reason=%s", error_class, reason)
        if error_details is not None:
            error_details["error_class"] = error_class
            error_details["reason"] = reason
        return False


def _webhook_configured() -> bool:
    return bool(getattr(settings, "BREACH_NOTIFICATION_WEBHOOK_URL", None))


def _record_delivery(entry: AuditLog, delivered: bool, error_details: dict, run_id: str | None) -> AuditLog:
    """Append the outcome of one delivery attempt for finding ``entry``."""
    return audit_event(
        AuditLog.Action.BREACH_SCAN_COMPLETED,
        user=None,
        facility=entry.facility,
        target_type="AuditLog",
        target_id=entry.pk,
        detail={
            "category": WEBHOOK_DELIVERY_CATEGORY,
            "kind": (entry.detail or {}).get("kind"),
            "result": WEBHOOK_DELIVERED if delivered else WEBHOOK_FAILED,
            "run_id": run_id,
            **error_details,
        },
    )


def _open_deliveries(facility, *, run_id: str | None = None) -> list[AuditLog]:
    """Find the alarms of one chain that no webhook attempt delivered (Refs #2719, #3316).

    One rule for a facility's chain and the system chain. A stored alarm
    stays open until an attempt delivered it: after a failed attempt, and
    also without any attempt, because the run that stored it may have ended
    before its first delivery, the webhook may have been configured since,
    and the login path stores its alarm for the scan to deliver. An alarm
    that this run (``run_id``) attempted already is not open for it again.

    Bounded by the 24-hour dedup window of ``_already_reported``: inside it the
    finding row stands for the ongoing pattern and suppresses a new one; after
    it, a still-active pattern produces a fresh finding with its own delivery,
    so redelivering the old one would only duplicate the alarm.
    """
    cutoff = timezone.now() - timedelta(hours=24)
    failed: set[str] = set()
    settled: set[str] = set()
    for target_id, result, attempt_run in AuditLog.objects.filter(
        facility=facility,
        action=AuditLog.Action.BREACH_SCAN_COMPLETED,
        target_type="AuditLog",
        detail__category=WEBHOOK_DELIVERY_CATEGORY,
        timestamp__gte=cutoff,
    ).values_list("target_id", "detail__result", "detail__run_id"):
        if result == WEBHOOK_DELIVERED or (run_id is not None and attempt_run == run_id):
            settled.add(target_id)
        elif result == WEBHOOK_FAILED:
            failed.add(target_id)
    # A previous failed delivery also identifies older findings without a kind.
    findings = Q(target_type="System" if facility is None else "Facility", detail__has_key="kind")
    return list(
        AuditLog.objects.filter(
            findings | Q(pk__in=failed),
            facility=facility,
            action=AuditLog.Action.SECURITY_VIOLATION,
            timestamp__gte=cutoff,
        )
        .exclude(pk__in=settled)
        .select_related("facility")
        .order_by("timestamp")
    )


def _payload_from_entry(entry: AuditLog) -> dict:
    """Rebuild the webhook payload of a recorded finding for redelivery."""
    detail = entry.detail or {}
    payload = {
        "facility": entry.facility.name if entry.facility is not None else None,
        "kind": detail.get("kind"),
        "count": detail.get("count"),
        "threshold": detail.get("threshold"),
        "window_minutes": detail.get("window_minutes"),
        "user_id": entry.user_id,
    }
    if entry.facility is None:
        payload["source_ip"] = detail.get("source_ip")
    payload["audit_id"] = str(entry.pk)
    payload["timestamp"] = entry.timestamp.isoformat()
    return payload


def count_failed_webhook_deliveries(run_id: str) -> int:
    """Count only this command invocation's failed attempts (Refs #2719)."""
    return AuditLog.objects.filter(
        action=AuditLog.Action.BREACH_SCAN_COMPLETED,
        detail__run_id=run_id,
        detail__category=WEBHOOK_DELIVERY_CATEGORY,
        detail__result=WEBHOOK_FAILED,
    ).count()


def record_finding(facility, finding: dict, *, run_id: str | None = None) -> AuditLog | None:
    """Decide one candidate and send only its own webhook after commit."""
    return _record_one(facility, finding, notify=True, run_id=run_id)


def _lock_finding_accounts(findings) -> dict:
    """Take the immediate alarm's account lock before the duplicate check (Refs #3316).

    The immediate alarm holds this lock from detection to its write, so a scan
    that checks afterwards sees that entry. Several accounts lock in key order.
    """
    from core.models import User

    user_ids = {finding["user_id"] for finding in findings if finding["user_id"] is not None}
    accounts = (
        User.objects.select_for_update(no_key=True, of=("self",))
        .prefetch_related("facility")
        .filter(pk__in=user_ids)
        .order_by("pk")
    )
    return {account.pk: account for account in accounts}


# Heuristics that count an account's rows by :func:`_sign_in_scope`.
SIGN_IN_KINDS = frozenset(
    {"failed_login_burst", "mfa_failure_burst", "distributed_login_attack", "super_admin_bruteforce"}
)
_SIGN_IN_FAILURES = (
    AuditLog.Action.LOGIN_FAILED,
    AuditLog.Action.MFA_FAILED,
    AuditLog.Action.WEBAUTHN_FAILED,
)


def _sign_in_scopes(kind: str, account, now=None) -> list:
    """The scopes that count *account*'s rows for *kind* now, its own first (Refs #3316).

    ``None`` is the system scan. It counts every row of a system account, and
    the system chain's rows of an account without a facility; the account's
    facility counts its other central rows. Failed attempts in a facility's
    chain count there, so that facility follows; a chain that holds only
    refusals at the wrong login page does not (Refs #3330). The account alarm
    concerns system accounts only.
    """
    from core.models import Facility, User

    if account.role == User.Role.SUPER_ADMIN:
        return [None]
    if kind == "super_admin_bruteforce":
        return []
    short_minutes = _get_threshold("BREACH_DETECTION_WINDOW_MINUTES", 60)
    long_minutes = _get_threshold("BREACH_DETECTION_LONG_WINDOW_MINUTES", 1440)
    chains = (
        AuditLog.objects.filter(
            IS_FAILED_ATTEMPT,
            user=account,
            facility__isnull=False,
            action__in=_SIGN_IN_FAILURES,
            timestamp__gte=_window_cutoff(max(short_minutes, long_minutes), now),
        )
        .exclude(facility_id=account.facility_id)
        .values("facility_id")
    )
    return [account.facility, *Facility.objects.filter(pk__in=chains).order_by("pk")]


def _sign_in_burst(kind: str, scope, account, now=None) -> dict | None:
    """Count *kind* for one account in one scope, from the current rows in the windows that end at *now*.

    The windows have no upper limit: a row written after *now* counts as well.
    """
    if kind == "super_admin_bruteforce":
        findings = detect_super_admin_login_bursts(account, now=now) if scope is None else []
    elif kind == "distributed_login_attack":
        findings = detect_distributed_login_attack(scope, user=account, now=now)
    elif kind == "mfa_failure_burst":
        findings = detect_mfa_failure_burst(scope, user=account, now=now)
    else:
        findings = detect_failed_login_burst(scope, user=account, now=now)
    return findings[0] if findings else None


def _sign_in_alarm_exists(kind: str, user_id) -> bool:
    """One sign-in alarm per kind and account stands for 24 hours, in any chain (Refs #3316).

    Like an alarm in the same chain, it stands for the ongoing pattern
    against the account: neither a changed count nor further attempts raise
    a second one within the 24 hours, also not in the chain that reports the
    account after a change of its role or facility. The alarm names the
    account, not the individual attempts that were counted, so a
    second alarm could not be told from a repeat of the first.
    """
    return AuditLog.objects.filter(
        action=AuditLog.Action.SECURITY_VIOLATION,
        user_id=user_id,
        detail__kind=kind,
        timestamp__gte=timezone.now() - timedelta(hours=24),
    ).exists()


def _write_alarm(scope, account, finding: dict) -> AuditLog:
    """Write the SECURITY_VIOLATION row of a finding to its scope's chain."""
    if scope is None:
        return audit_security_violation(
            None,
            account,
            target_type="System",
            target_id=None,
            reason=finding["kind"],
            kind=finding["kind"],
            count=finding["count"],
            threshold=finding["threshold"],
            window_minutes=finding["window_minutes"],
            source_ip=finding.get("source_ip"),
        )
    return audit_security_violation(
        scope,
        account,
        target_type="Facility",
        target_id=scope.pk,
        reason=finding["kind"],
        kind=finding["kind"],
        count=finding["count"],
        threshold=finding["threshold"],
        window_minutes=finding["window_minutes"],
    )


# Facility-wide mass heuristics, counted again under the chain lock (Refs #3347).
MASS_DETECTORS = {
    "mass_export": detect_mass_export,
    "mass_delete": detect_mass_delete,
    "mass_client_destruction": detect_mass_client_destruction,
}


def _recount(scope, finding, counted: dict) -> dict | None:
    """Count a mass or anonymous finding again under its held chain lock (Refs #3347, #3360).

    ``counted`` keeps the result, so that a decision counts each facility
    and kind, and all anonymous failures together, only once.
    """
    kind, as_of = finding["kind"], finding.get("as_of")
    key = (scope and scope.pk, kind if scope is not None else None)
    if key not in counted:
        current = detect_anonymous_login_bursts(now=as_of) if scope is None else MASS_DETECTORS[kind](scope, now=as_of)
        counted[key] = {(now["kind"], now["user_id"], now.get("source_ip")): now for now in current}
    return counted[key].get((kind, finding["user_id"], finding.get("source_ip")))


def _record_candidates(by_scope, *, include_marker=False, recount=True) -> list[AuditLog]:
    """Decide both scans together, before writing to any chain (Refs #3316, #3258).

    A writer may commit a row of a mass heuristic, or a failed sign-in with
    an unknown name, between the scan's count and its chain lock. With
    ``recount`` these findings are counted once more under the held lock,
    and the alarm states that count. The same thresholds decide: a candidate
    the recount no longer reaches raises no alarm, and an account or address
    the first count did not name raises none in this run (Refs #3347).

    Every count under a lock keeps the window start of the count that named
    the candidate, so the time spent waiting for the lock takes no row out
    of the window. Of two scans that named an account, the earlier decides
    (Refs #3360).
    """
    from core.models import User

    candidates: dict = {}
    other = []
    for scope, findings in by_scope.items():
        for finding in findings:
            if finding["kind"] in SIGN_IN_KINDS and finding["user_id"] is not None:
                candidates.setdefault((finding["kind"], finding["user_id"]), []).append(finding)
            else:
                other.append((scope, finding))

    # Also the accounts of the other findings: their alarm rows reference them. An
    # account change holds its account and then needs the chain lock (Refs #3316).
    named_once = [named[0] for named in candidates.values()]
    accounts = _lock_finding_accounts([*named_once, *(finding for _, finding in other)])
    sign_ins = []
    for (kind, user_id), named in candidates.items():
        account = accounts.get(user_id)
        if account is not None:
            now = min((finding["as_of"] for finding in named if finding.get("as_of")), default=None)
            sign_ins.append((kind, account, now, _sign_in_scopes(kind, account, now)))

    scopes = [scope for scope, _ in other]
    # A facility can also count central failures after a demotion.
    if include_marker or sign_ins:
        scopes.append(None)
    for *_, destinations in sign_ins:
        scopes.extend(destinations)
    # Before the transaction's first alarm row (Refs #3258).
    lock_chains({scope.pk if scope is not None else None for scope in scopes})

    # The alarm records the snapshot of this final count. After a promotion, a writer
    # in the former facility can still commit another failure before the alarm insert.
    entries = []
    for kind, account, now, destinations in sign_ins:
        if _sign_in_alarm_exists(kind, account.pk):
            continue
        for scope in destinations:
            burst = _sign_in_burst(kind, scope, account, now)
            if burst is not None:
                entries.append(_write_alarm(scope, account, burst))
                break
    counted: dict = {}
    for scope, finding in other:
        if _already_reported_system(finding) if scope is None else _already_reported(scope, finding):
            continue
        current = _recount(scope, finding, counted) if recount else finding
        if current is None:
            continue
        account = User.objects.filter(pk=current["user_id"]).first() if scope is not None else None
        entries.append(_write_alarm(scope, account, current))
    return entries


def _record_one(scope, finding, *, notify, run_id):
    # A sign-in decision may read and write a different chain.
    with _chain_scope(None if finding["kind"] in SIGN_IN_KINDS else scope):
        # A mass or anonymous finding handed in by a caller keeps its count.
        entries = _record_candidates({scope: [finding]}, recount=False)
    if not entries:
        return None
    if notify:
        transaction.on_commit(partial(_deliver_scan, (), entries, run_id=run_id))
    return entries[0]


def _already_reported_system(finding: dict) -> bool:
    """Deduplicate system findings for 24 hours by kind, account and source IP."""
    last_24h = timezone.now() - timedelta(hours=24)
    qs = AuditLog.objects.filter(
        facility__isnull=True,
        action=AuditLog.Action.SECURITY_VIOLATION,
        timestamp__gte=last_24h,
    )
    source_ip = finding.get("source_ip")
    for entry in qs.iterator():
        detail = entry.detail or {}
        if (
            detail.get("kind") == finding["kind"]
            and detail.get("source_ip") == source_ip
            and entry.user_id == finding["user_id"]
        ):
            return True
    return False


def record_system_finding(finding: dict, *, notify=True, run_id: str | None = None) -> AuditLog | None:
    """Record a facility-less finding, retaining a known target account.

    A finding about an account is decided under the account lock like every
    sign-in alarm and goes to the scope that reports it now (Refs #3316).
    Deduplicate anonymous findings by kind and source IP. Scheduled scans may
    notify through the existing hardened webhook, after the commit; an
    immediate login alarm never does, the next scan delivers it.
    """
    return _record_one(None, finding, notify=notify, run_id=run_id)


def _log_further_error(event, exc) -> None:
    """Class and stack only: the message of a database error can quote values of a row."""
    logger.error("%s: %s\n%s", event, type(exc).__name__, "".join(traceback.format_tb(exc.__traceback__)))


@contextmanager
def _independent_step(errors):
    """Keep the error of one step of a run in *errors*, so that the next step follows (Refs #3360).

    The run ends with the first error (:func:`raise_first_error`); every
    further one is logged here. With ``None`` instead of a list the error
    passes: inside an outer transaction no further statement can run.

    A lost connection is closed, so that the next step opens a new one. The
    session starts anew there: each step has to set its row access and to take
    its locks itself.
    """
    try:
        yield
    except Exception as exc:
        if errors is None:
            raise
        if errors:
            _log_further_error("breach_scan_step_failed", exc)
        errors.append(exc)
        if not connection.is_usable():
            connection.close()


def _commits_each_step(errors) -> bool:
    """Whether the steps of this run commit on their own, that is, no caller has a transaction open.

    A caller that collects ``errors`` found that out before its first step. Asking
    again needs a connection: after a failed step the database may be away, and
    that error would hide the first one (Refs #3360).
    """
    return errors is not None or transaction.get_autocommit()


def raise_first_error(errors) -> None:
    """End a run whose steps left *errors* with the first one, unchanged."""
    if errors:
        raise errors[0]


def run_all_detections(facility, *, run_id: str | None = None, collect=None, errors=None) -> list[AuditLog]:
    """Scan a facility alone, or as one step of a full scan, which passes ``collect``.

    Each detector commits its alarms before the next runs, and a failing one
    stops no other: the rows may have left the short window by the next run,
    which would then never warn (Refs #3316, #3360).
    A full scan passes ``errors`` to collect the failures of all its steps,
    never inside a transaction; without it the first one is raised once every
    detector has run.
    The chains in ``collect`` get their open alarms delivered by the system
    scan; a facility scanned alone sends them itself, also after a failure.
    Inside an outer transaction all candidates get one decision at the end.
    """
    from core.services.system import rls_bypass_for_read

    sign_in_detectors = (detect_failed_login_burst, detect_mfa_failure_burst, detect_distributed_login_attack)
    mass_detectors = (detect_mass_export, detect_mass_delete, detect_mass_client_destruction)
    full_scan = collect is not None
    if _commits_each_step(errors):
        failures = [] if errors is None else errors
        if full_scan:
            # Before the first step: the run sends this chain's open alarms also after a failure.
            collect[facility] = []
        entries: list[AuditLog] = []
        for detect_sign_in in sign_in_detectors:
            with _independent_step(failures):
                # In a full scan a system account can be a candidate; only the system chain can warn about it.
                with rls_bypass_for_read():
                    found = detect_sign_in(facility, candidates=full_scan)
                if found:
                    with _chain_scope(None):
                        stored = _record_candidates({facility: found})
                    entries.extend(stored)
        for detect_mass in mass_detectors:
            with _independent_step(failures):
                with _chain_scope(facility):
                    found = detect_mass(facility)
                    stored = _record_candidates({facility: found}) if found else []
                entries.extend(stored)
        if full_scan:
            for entry in entries:
                # The account may have moved to a facility that this run does not scan.
                collect.setdefault(entry.facility, [])
        else:
            _deliver_scan((facility,), entries, run_id=run_id, errors=failures)
        if errors is None:
            raise_first_error(failures)
        return entries

    # An outer transaction needs all its chain locks before the first insert.
    with rls_bypass_for_read():
        findings = [finding for detect_sign_in in sign_in_detectors for finding in detect_sign_in(facility)]
    for detect_mass in mass_detectors:
        findings.extend(detect_mass(facility))
    if full_scan:
        collect[facility] = findings
        return []
    with _chain_scope(None):
        entries = _record_candidates({facility: findings})
    transaction.on_commit(partial(_deliver_scan, (facility,), entries, run_id=run_id))
    return entries


def _system_detectors(full_scan: bool) -> tuple:
    """The system heuristics; only a full scan needs to cover accounts that left a facility since its scan."""
    return (
        detect_anonymous_login_bursts,
        partial(detect_super_admin_login_bursts, candidates=full_scan),
        partial(detect_failed_login_burst, None, candidates=full_scan),
        partial(detect_mfa_failure_burst, None, candidates=full_scan),
        partial(detect_distributed_login_attack, None, candidates=full_scan),
    )


def _run_system_detections(*, run_id: str | None = None, collected=None) -> list[AuditLog]:
    """Complete the candidates under the system RLS context before taking any account locks."""
    full_scan = collected is not None
    system = [finding for detect in _system_detectors(full_scan) for finding in detect()]
    return _record_candidates({**(collected or {}), None: system}, include_marker=full_scan)


# Serialises the system scans while a webhook is configured; the same key
# across releases (Refs #2719).
SYSTEM_DELIVERY_LOCK = "system-breach-delivery"


@contextmanager
def _chain_scope(scope):
    """Use one transaction-local RLS context and restore the caller's even inside an outer transaction."""
    from core.services.system import atomic_with_first_error

    if connection.vendor != "postgresql":
        with atomic_with_first_error():
            yield
        return
    setting, value = ("app.is_super_admin", "true") if scope is None else ("app.current_facility_id", str(scope.pk))
    with atomic_with_first_error(), connection.cursor() as cur:
        cur.execute("SELECT current_setting(%s, true)", [setting])
        previous = cur.fetchone()[0] or ""
        cur.execute("SELECT set_config(%s, %s, true)", [setting, value])
        yield
        # Not after an error: the rollback of this block restores the setting, and a statement in
        # the aborted transaction would replace the error with its own (Refs #3360).
        cur.execute("SELECT set_config(%s, %s, true)", [setting, previous])


def _delivery_lock(scope) -> str:
    """Name of the session lock that serialises the webhook deliveries of one chain."""
    return SYSTEM_DELIVERY_LOCK if scope is None else f"facility-breach-delivery-{scope.pk}"


@contextmanager
def _delivery_turn(scope):
    """Hold the delivery lock of one chain; an error of the body is not replaced by one of the release.

    On a lost connection the release fails as well, but the lock ended with the
    session (Refs #3360).
    """
    if connection.vendor != "postgresql":
        yield
        return

    def call(function):
        with connection.cursor() as cur:
            cur.execute(f"SELECT {function}(hashtextextended(%s, 0))", [_delivery_lock(scope)])

    call("pg_advisory_lock")
    try:
        yield
    except BaseException:
        try:
            call("pg_advisory_unlock")
        except Error as exc:
            _log_further_error("breach_delivery_unlock_failed", exc)
        raise
    call("pg_advisory_unlock")


def _deliver(scope, *, run_id: str | None = None, only=None) -> None:
    """Send the webhooks of one chain's open alarms: the one delivery rule (Refs #3316).

    Runs after the commit of the alarms, so no account or chain lock is
    held: an immediate alarm or an administrative change of an account does
    not wait for a webhook request. One attempt per stored alarm that no
    attempt delivered yet and that this run did not attempt, new or older;
    ``only`` limits the attempts to those alarms. A session lock per chain
    keeps overlapping runs apart without a transaction: the second reads
    the delivery state after the first recorded its attempts, so no alarm is
    sent twice. It is taken while this session holds no other lock, and
    only a chain lock follows it. Each attempt records its outcome in its
    own short transaction under the chain's RLS context, so no request
    holds a chain lock either.
    """
    with _delivery_turn(scope):
        with _chain_scope(scope):
            queue = _open_deliveries(scope, run_id=run_id)
        for entry in queue:
            if only is not None and entry.pk not in only:
                continue
            error_details: dict = {}
            # The first delivery sends what a retry sends: the stored entry.
            delivered = _post_webhook(_payload_from_entry(entry), error_details=error_details)
            with _chain_scope(scope):
                _record_delivery(entry, delivered, error_details, run_id)


def _deliver_scan(scopes, entries, *, run_id: str | None, errors=None) -> None:
    """Catch up scanned chains and deliver only the new alarms handed to other chains.

    With ``errors`` a chain whose delivery fails does not hold back the others (Refs #3360).
    """
    if not _webhook_configured():
        return
    queues: dict = dict.fromkeys(scopes)
    for entry in entries:
        if entry.facility not in scopes:
            queues.setdefault(entry.facility, set()).add(entry.pk)
    for scope, only in queues.items():
        with _independent_step(errors):
            _deliver(scope, run_id=run_id, only=only)


def _serialise_system_scans() -> None:
    """Keep overlapping system scans apart, across releases: the first lock of their transaction (Refs #2719)."""
    if connection.vendor == "postgresql" and _webhook_configured():
        with connection.cursor() as cur:
            cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", [SYSTEM_DELIVERY_LOCK])


def run_system_detections(*, run_id: str | None = None, collected=None, errors=None) -> list[AuditLog]:
    """Run the system heuristics, then deliver the open alarms of the system chain and of every scanned one.

    The last step of a full scan: each detector commits its alarms on its
    own and the delivery follows also if one failed, here or in a facility.
    ``errors`` is the list :func:`run_all_detections` describes. A run on its
    own, or inside an outer transaction, decides the system and any collected
    facility candidates together and delivers after the commit.
    """
    scopes = (*(collected or {}), None)
    if collected is not None and not any(collected.values()) and _commits_each_step(errors):
        failures = [] if errors is None else errors
        entries: list[AuditLog] = []
        for detect in _system_detectors(full_scan=True):
            with _independent_step(failures):
                with _chain_scope(None):
                    _serialise_system_scans()
                    found = detect()
                    stored = _record_candidates({None: found}) if found else []
                entries.extend(stored)
        _deliver_scan(scopes, entries, run_id=run_id, errors=failures)
        if errors is None:
            raise_first_error(failures)
        return entries
    with _chain_scope(None):
        _serialise_system_scans()
        if collected is None:
            entries = _run_system_detections(run_id=run_id)
        else:
            entries = _run_system_detections(run_id=run_id, collected=collected)
    transaction.on_commit(partial(_deliver_scan, scopes, entries, run_id=run_id))
    return entries
