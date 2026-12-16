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

Webhook delivery (Refs #2719): every attempt appends its own audit row; a
failed delivery is retried by the next run inside the same 24-hour window,
without a second SECURITY_VIOLATION row, and turns ``detect_breaches`` red.
"""

from __future__ import annotations

import http.client
import ipaddress
import json
import logging
import socket
import urllib.error
import urllib.request
from datetime import timedelta
from urllib.parse import urlparse

from django.conf import settings
from django.db import connection, transaction
from django.db.models import Count, Q
from django.utils import timezone

from core.models import AuditLog
from core.services.audit import audit_event, audit_security_violation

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


def _window_cutoff(minutes: int):
    return timezone.now() - timedelta(minutes=minutes)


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
) -> dict | None:
    """Ein Finding pro Subjekt: das kurze Fenster hat Vorrang, sonst greift das
    sekundaere Langzeitfenster (Refs #1368 — low-and-slow unter der 60-min-
    Schwelle). Nie zwei Findings desselben ``kind`` fuers selbe Subjekt, damit die
    24h-Dedup (kind, user) sauber bleibt und kein Doppelalarm entsteht."""
    if short_count >= short_threshold:
        return _finding(kind, user_id, short_count, short_threshold, short_minutes)
    if long_count >= long_threshold:
        return _finding(kind, user_id, long_count, long_threshold, long_minutes)
    return None


def _sign_in_scope(facility):
    """Sign-in rows of one facility's accounts, or of system accounts (Refs #3316).

    The account's current role decides. The system scan counts a system
    account's rows wherever they were written; a facility never counts them,
    including rows an earlier release wrote to its chain.
    """
    from core.models import User

    if facility is None:
        return AuditLog.objects.filter(user__role=User.Role.SUPER_ADMIN)
    return AuditLog.objects.filter(facility=facility).exclude(user__role=User.Role.SUPER_ADMIN)


def _detect_user_action_burst(facility, *, action, kind, short_threshold, long_threshold, sign_in=False) -> list[dict]:
    """Pro-(bekanntem-)User-Burst einer Action ueber zwei Fenster (kurz + Langzeit).

    Eine einzige Aggregat-Query zaehlt beide Fenster (bedingtes ``Count`` ueber
    das kurze Fenster als Teilmenge des Langzeitfensters).

    ``action`` ist ein einzelner Wert **oder** eine Menge von Werten, die
    zusammen EINE Signatur bilden (Refs #2033: ``MFA_FAILED`` und
    ``WEBAUTHN_FAILED`` sind derselbe Angriff auf den zweiten Faktor und
    duerfen nicht in zwei Halb-Zaehler zerfallen, die beide unter der Schwelle
    bleiben). ``AuditLog.Action``-Werte sind ``str``, daher genuegt die
    ``isinstance``-Weiche.

    ``sign_in`` selects the rows by :func:`_sign_in_scope` instead of the
    facility's chain."""
    actions = (action,) if isinstance(action, str) else tuple(action)
    short_minutes = _get_threshold("BREACH_DETECTION_WINDOW_MINUTES", 60)
    long_minutes = _get_threshold("BREACH_DETECTION_LONG_WINDOW_MINUTES", 1440)
    short_cutoff = _window_cutoff(short_minutes)
    scope = _sign_in_scope(facility) if sign_in else AuditLog.objects.filter(facility=facility)
    rows = (
        scope.filter(
            action__in=actions,
            timestamp__gte=_window_cutoff(long_minutes),
        )
        .values("user")
        .annotate(
            long_c=Count("id"),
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
        )
        if finding is not None:
            findings.append(finding)
    return findings


# Category prefix of audit rows that record a decision on a retention proposal.
RETENTION_PROPOSAL_CATEGORY_PREFIX = "retention_proposal_"


def _detect_facility_action_burst(
    facility, *, actions, kind, short_threshold, long_threshold, exclude=None
) -> list[dict]:
    """Facility-wide burst of a set of actions over two windows (short and long).

    ``exclude`` is an optional ``Q`` of rows that carry one of ``actions`` but
    do not count towards the burst."""
    short_minutes = _get_threshold("BREACH_DETECTION_WINDOW_MINUTES", 60)
    long_minutes = _get_threshold("BREACH_DETECTION_LONG_WINDOW_MINUTES", 1440)
    short_cutoff = _window_cutoff(short_minutes)
    rows = AuditLog.objects.filter(
        facility=facility,
        action__in=actions,
        timestamp__gte=_window_cutoff(long_minutes),
    )
    if exclude is not None:
        rows = rows.exclude(exclude)
    agg = rows.aggregate(
        long_c=Count("id"),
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
    )
    return [finding] if finding is not None else []


def detect_failed_login_burst(facility) -> list[dict]:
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
    )


def detect_mfa_failure_burst(facility) -> list[dict]:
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
    )


def detect_mass_export(facility) -> list[dict]:
    """Mehr als N EXPORT-Aktionen pro User im Fenster (kurz + Langzeit)."""
    return _detect_user_action_burst(
        facility,
        action=AuditLog.Action.EXPORT,
        kind="mass_export",
        short_threshold=_get_threshold("BREACH_EXPORT_THRESHOLD", 10),
        long_threshold=_get_threshold("BREACH_EXPORT_THRESHOLD_LONG", 30),
    )


def detect_mass_delete(facility) -> list[dict]:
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
    )


def detect_mass_client_destruction(facility) -> list[dict]:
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
    )


def detect_distributed_login_attack(facility) -> list[dict]:
    """Fehlversuche gegen EINEN Account von VIELEN distinkten Quell-IPs (Refs #1372).

    Victim-Lockout-/Distributed-Bruteforce-Signatur: der bewusst beibehaltene
    10/h-Username-Ratelimit (Anti-Botnet, #598) wird NICHT verschaerft, aber die
    Signatur wird als Monitor-only-Alarm sichtbar gemacht. Gezaehlt wird die
    Anzahl distinkter Quell-IPs pro (bekanntem) User im Fenster."""
    ip_threshold = _get_threshold("BREACH_DISTRIBUTED_LOGIN_IP_THRESHOLD", 10)
    minutes = _get_threshold("BREACH_DETECTION_WINDOW_MINUTES", 60)
    rows = (
        _sign_in_scope(facility)
        .filter(
            action=AuditLog.Action.LOGIN_FAILED,
            timestamp__gte=_window_cutoff(minutes),
        )
        .values("user")
        .annotate(distinct_ips=Count("ip_address", distinct=True))
        .filter(distinct_ips__gte=ip_threshold)
    )
    findings = []
    for row in rows:
        if row["user"] is None:
            continue
        findings.append(_finding("distributed_login_attack", row["user"], row["distinct_ips"], ip_threshold, minutes))
    return findings


def detect_super_admin_login_bursts(user=None) -> list[dict]:
    """Find ten failures in fifteen minutes against known system admins.

    Like the other sign-in heuristics, the account's current role decides:
    failures still in a facility chain (written before the deploy or before a
    promotion) count as well (Refs #3316).
    """
    from core.services.security.login_lockout import LOCKOUT_THRESHOLD, LOCKOUT_WINDOW

    base = _sign_in_scope(None).filter(
        action=AuditLog.Action.LOGIN_FAILED,
        timestamp__gte=timezone.now() - LOCKOUT_WINDOW,
    )
    if user is not None:
        base = base.filter(user=user)
    return [
        _finding("super_admin_bruteforce", row["user"], row["count"], LOCKOUT_THRESHOLD, 15)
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


def detect_anonymous_login_bursts() -> list[dict]:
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
    # Exakt die ``on_user_login_failed``-Semantik fuer unbekannte Usernames:
    # weder User- NOCH Facility-Zuordnung. ``facility__isnull=True`` schliesst
    # facility-gescopte Zeilen aus, deren User spaeter geloescht wurde
    # (``on_delete=SET_NULL`` -> user=NULL bei gesetzter Facility) — die gehoeren
    # NICHT in den anonymen Burst.
    base = AuditLog.objects.filter(
        action=AuditLog.Action.LOGIN_FAILED,
        user__isnull=True,
        facility__isnull=True,
        timestamp__gte=_window_cutoff(minutes),
    )
    findings = []
    per_ip = (
        base.exclude(ip_address__isnull=True).values("ip_address").annotate(c=Count("id")).filter(c__gte=ip_threshold)
    )
    for row in per_ip:
        findings.append(
            _finding("anonymous_login_burst", None, row["c"], ip_threshold, minutes, source_ip=row["ip_address"])
        )
    total = base.count()
    if total >= total_threshold:
        findings.append(_finding("anonymous_login_flood", None, total, total_threshold, minutes, source_ip=None))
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


def _notify(entry: AuditLog, payload: dict, *, run_id: str | None = None) -> bool | None:
    """Send the webhook for ``entry`` and record the outcome (Refs #2719).

    Returns ``None`` without a configured URL — no attempt, no delivery row,
    as before. A rejected URL counts as a failed delivery: the operator set an
    address that cannot be reached.
    """
    if not _webhook_configured():
        return None
    error_details: dict = {}
    delivered = _post_webhook(payload, error_details=error_details)
    _record_delivery(entry, delivered, error_details, run_id)
    return delivered


def _open_deliveries(facility) -> list[AuditLog]:
    """Find unacknowledged webhook deliveries in the requested scope.

    Bounded by the 24-hour dedup window of ``_already_reported``: inside it the
    finding row stands for the ongoing pattern and suppresses a new one; after
    it, a still-active pattern produces a fresh finding with its own delivery,
    so redelivering the old one would only duplicate the alarm.
    """
    cutoff = timezone.now() - timedelta(hours=24)
    failed: set[str] = set()
    delivered: set[str] = set()
    for target_id, result in AuditLog.objects.filter(
        facility=facility,
        action=AuditLog.Action.BREACH_SCAN_COMPLETED,
        target_type="AuditLog",
        detail__category=WEBHOOK_DELIVERY_CATEGORY,
        timestamp__gte=cutoff,
    ).values_list("target_id", "detail__result"):
        (delivered if result == WEBHOOK_DELIVERED else failed).add(target_id)
    pending = failed - delivered
    if facility is not None and not pending:
        return []
    eligible = Q(pk__in=pending)
    if facility is None:
        # The login path logs this finding immediately and leaves delivery to the scan.
        eligible |= Q(target_type="System", detail__kind="super_admin_bruteforce") & ~Q(pk__in=delivered)
    return list(
        AuditLog.objects.filter(
            eligible,
            facility=facility,
            action=AuditLog.Action.SECURITY_VIOLATION,
            timestamp__gte=cutoff,
        )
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


def _redeliver_open(facility, *, run_id: str | None = None) -> None:
    """One more attempt per open delivery; no new SECURITY_VIOLATION row."""
    if not _webhook_configured():
        return
    for entry in _open_deliveries(facility):
        _notify(entry, _payload_from_entry(entry), run_id=run_id)


def count_failed_webhook_deliveries(run_id: str) -> int:
    """Count only this command invocation's failed attempts (Refs #2719)."""
    return AuditLog.objects.filter(
        action=AuditLog.Action.BREACH_SCAN_COMPLETED,
        detail__run_id=run_id,
        detail__category=WEBHOOK_DELIVERY_CATEGORY,
        detail__result=WEBHOOK_FAILED,
    ).count()


def record_finding(facility, finding: dict, *, run_id: str | None = None) -> AuditLog | None:
    """Schreibt SECURITY_VIOLATION-AuditLog + Webhook (sofern konfiguriert).

    Idempotent: deduplicate ueber 24h gegen denselben (kind, user)-
    Tatbestand. Returns None, wenn bereits gemeldet.

    Refs #901: nutzt den typed ``audit_security_violation``-Helper. Die
    User-Referenz wird ueber einen leichten ``filter(pk=…).first()``-Lookup
    aufgeloest — Findings sind selten genug, dass der Round-Trip
    unproblematisch ist; der Helper akzeptiert ``user=None``, falls der
    User zwischenzeitlich geloescht wurde.
    """
    from core.models import User

    if _already_reported(facility, finding):
        return None
    user = User.objects.filter(pk=finding["user_id"]).first()
    entry = audit_security_violation(
        facility,
        user,
        target_type="Facility",
        target_id=facility.pk,
        reason=finding["kind"],
        kind=finding["kind"],
        count=finding["count"],
        threshold=finding["threshold"],
        window_minutes=finding["window_minutes"],
    )
    _notify(
        entry,
        {
            "facility": facility.name,
            "kind": finding["kind"],
            "count": finding["count"],
            "threshold": finding["threshold"],
            "window_minutes": finding["window_minutes"],
            "user_id": finding["user_id"],
            "audit_id": str(entry.pk),
            "timestamp": entry.timestamp.isoformat(),
        },
        run_id=run_id,
    )
    return entry


def _lock_finding_accounts(findings) -> None:
    """Take the immediate alarm's account lock before the duplicate check (Refs #3316).

    The immediate alarm holds this lock from detection to its write, so a scan
    that checks afterwards sees that entry. Several accounts lock in key order.
    """
    from core.models import User

    user_ids = sorted({finding["user_id"] for finding in findings if finding["user_id"] is not None})
    if user_ids:
        list(User.objects.select_for_update(no_key=True).filter(pk__in=user_ids).order_by("pk").values_list("pk"))


def _already_reported_system(finding: dict) -> bool:
    """Deduplicate system findings for 24 hours by kind, account and source IP."""
    last_24h = timezone.now() - timedelta(hours=24)
    chains = Q(facility__isnull=True)
    if finding.get("user_id") is not None:
        # A warning an earlier release raised for this account in a facility's
        # chain counts as reported (Refs #3316).
        chains |= Q(user_id=finding["user_id"])
    qs = AuditLog.objects.filter(
        chains,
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

    Deduplicate by kind, account and source IP. Scheduled scans may notify
    through the existing hardened webhook; immediate login alarms never do.
    """
    from core.models import User

    with transaction.atomic():
        _lock_finding_accounts([finding])
        if _already_reported_system(finding):
            return None
        user = (
            User.objects.filter(pk=finding["user_id"], role=User.Role.SUPER_ADMIN).first()
            if finding["user_id"] is not None
            else None
        )
        entry = audit_security_violation(
            None,
            user,
            target_type="System",
            target_id=None,
            reason=finding["kind"],
            kind=finding["kind"],
            count=finding["count"],
            threshold=finding["threshold"],
            window_minutes=finding["window_minutes"],
            source_ip=finding.get("source_ip"),
        )
    if notify:
        _notify(
            entry,
            {
                "facility": None,
                "kind": finding["kind"],
                "count": finding["count"],
                "threshold": finding["threshold"],
                "window_minutes": finding["window_minutes"],
                "user_id": finding["user_id"],
                "source_ip": finding.get("source_ip"),
                "audit_id": str(entry.pk),
                "timestamp": entry.timestamp.isoformat(),
            },
            run_id=run_id,
        )
    return entry


def run_all_detections(facility, *, run_id: str | None = None) -> list[AuditLog]:
    """Fuehrt alle facility-gescopten Heuristiken aus, schreibt Findings, gibt
    geschriebene Eintraege zurueck. Die installationsweiten (facility-losen)
    Heuristiken laufen separat ueber ``run_system_detections``."""
    # Refs #2719: retry before detecting, so a delivery that fails in this
    # run gets its next attempt in the next run, not twice in one run.
    _redeliver_open(facility, run_id=run_id)
    new_entries: list[AuditLog] = []
    for detector in (
        detect_failed_login_burst,
        detect_mfa_failure_burst,
        detect_mass_export,
        detect_mass_delete,
        detect_mass_client_destruction,
        detect_distributed_login_attack,
    ):
        for finding in detector(facility):
            entry = record_finding(facility, finding, run_id=run_id)
            if entry is not None:
                new_entries.append(entry)
    return new_entries


def _run_system_detections(*, run_id: str | None = None) -> list[AuditLog]:
    """Reine Detection-Schleife (ohne GUC-Handling) — der ``facility=NULL``-Read
    UND die facility-losen Writes muessen im ``app.is_super_admin``-Scope laufen
    (siehe ``run_system_detections``)."""
    # Account heuristics with ``None`` read the system accounts' rows in every chain.
    findings = (
        *detect_anonymous_login_bursts(),
        *detect_super_admin_login_bursts(),
        *detect_failed_login_burst(None),
        *detect_mfa_failure_burst(None),
        *detect_distributed_login_attack(None),
    )
    # Account locks come before any write to the system chain, in the same
    # order as an immediate alarm takes them (Refs #3316).
    _lock_finding_accounts(findings)
    _redeliver_open(None, run_id=run_id)
    new_entries: list[AuditLog] = []
    for finding in findings:
        entry = record_system_finding(finding, run_id=run_id)
        if entry is not None:
            new_entries.append(entry)
    return new_entries


def run_system_detections(*, run_id: str | None = None) -> list[AuditLog]:
    """Fuehrt die installationsweiten (facility-losen) Heuristiken aus (Refs #1368).

    Einmal pro Scan-Lauf, NICHT je Facility. Setzt den ``app.is_super_admin``-
    GUC, damit die ``facility=None``-AuditLog-Zeilen (Fehlversuche gegen
    unbekannte Usernames) unter RLS sichtbar sind (Read) und der facility-lose
    SECURITY_VIOLATION geschrieben werden kann — dieselbe sanktionierte Bypass-
    Mechanik wie im ``/system/``-Bereich (Migration 0085). Unter einer
    SUPERUSER/BYPASSRLS-Cron-Rolle ist das GUC-Setzen ein harmloser No-Op.

    Der Bypass wird — analog zu ``chain._system_chain_latest_link_raw`` — TRANSAKTIONS-
    LOKAL (``SET LOCAL``/``is_local=true``) innerhalb einer ``transaction.atomic``
    gesetzt und im ``finally`` auf den Vorwert zurueckgesetzt. So bleibt das
    Superuser-GUC NICHT auf einer (gepoolten) Connection stehen — ``run_system_
    detections`` ist eine exportierte Funktion und koennte kuenftig auf einer
    Web-/Test-Connection laufen (latenter Privilege-Leak sonst). Read UND Writes
    laufen bewusst INNERHALB des GUC-Scopes, sonst saehen die ``facility=NULL``-
    Reads unter RLS nichts."""
    if connection.vendor != "postgresql":
        # Ohne Postgres kein RLS/GUC — direkt ausfuehren.
        return _run_system_detections(run_id=run_id)

    with connection.cursor() as cur:
        cur.execute("SELECT current_setting('app.is_super_admin', true)")
        previous = cur.fetchone()[0] or ""
    with transaction.atomic(), connection.cursor() as cur:
        if _webhook_configured():
            # Overlapping scans must read delivery state after the first scan commits.
            cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", ["system-breach-delivery"])
        cur.execute("SELECT set_config('app.is_super_admin', 'true', true)")
        try:
            return _run_system_detections(run_id=run_id)
        finally:
            # is_local=true: gilt fuer die laufende Transaktion; wird beim Commit
            # ohnehin verworfen — der explizite Restore spiegelt das chain.py-
            # Save/Restore-Muster und haelt den Vorwert waehrend der Transaktion.
            cur.execute("SELECT set_config('app.is_super_admin', %s, true)", [previous])
