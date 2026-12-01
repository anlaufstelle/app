"""Cron-Last-Run-Checks fürs Compliance-Dashboard (Refs #794, #919).

Jedes per systemd-Timer laufende Command schreibt nach Erfolg einen
``*_COMPLETED``-AuditLog-Marker (``facility=None``). Diese Helper lesen
den jüngsten Marker je Job und melden OK/WARNING/CRITICAL nach Alter —
analog zu :func:`core.services.compliance.retention._retention_checks`.

Backup und Retention haben eigene Helper (``backup.py``/``retention.py``)
und bleiben in ihren Kategorien; hier nur die drei bisher unüberwachten
Jobs unter der Kategorie „Hintergrundjobs".
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db import connection
from django.db.migrations.recorder import MigrationRecorder
from django.db.models import Q
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.translation import gettext as _

from core.models import AuditLog
from core.services import ops_thresholds
from core.services.compliance import _clock
from core.services.compliance._types import ComplianceCategory, ComplianceCheck, ComplianceStatus

_CATEGORY = ComplianceCategory.BACKGROUND_JOBS

# Default schedule of ``create_statistics_snapshots`` in ``deploy/crontab`` (``0 4 1 * *``); the cron
# service runs it in ``TZ``, whose default is ``settings.TIME_ZONE``. A guard keeps both in sync (#2922).
SNAPSHOT_SCHEDULE_DAY = 1
SNAPSHOT_SCHEDULE_TIME = time(4, 0)
# Grace period after a scheduled run before a missing success counts as overdue.
SNAPSHOT_RUN_GRACE = timedelta(hours=1)


def _cron_action_hint() -> str:
    return _("docker compose -f docker-compose.prod.yml logs cron prüfen (Ops-Runbook § 3.2).")


def _latest(action: str) -> AuditLog | None:
    entries = AuditLog.objects.filter(action=action, facility__isnull=True)
    if action in {AuditLog.Action.SNAPSHOT_RUN_COMPLETED, AuditLog.Action.BREACH_SCAN_COMPLETED}:
        successful = Q(
            detail__job_run__status="success",
            detail__job_run__skipped=0,
            detail__job_run__failed=0,
        )
        outcomes = successful
        if action == AuditLog.Action.BREACH_SCAN_COMPLETED:
            # A failed full scan must stay visible until a complete success.
            outcomes |= Q(detail__job_run__status="failed")
        entries = entries.filter(outcomes, detail__job_run__scope="installation")
    return entries.order_by("-timestamp").only("timestamp", "detail").first()


def _age_hours(entry: AuditLog) -> float:
    return (_clock.now() - entry.timestamp).total_seconds() / 3600.0


def has_successful_snapshot_run() -> bool:
    """True once a complete installation-wide snapshot run succeeded (#2583 semantics)."""
    return _latest(AuditLog.Action.SNAPSHOT_RUN_COMPLETED) is not None


def _schedule_zone() -> ZoneInfo:
    return ZoneInfo(settings.TIME_ZONE)


def next_snapshot_run(after: datetime) -> datetime:
    """First scheduled snapshot run strictly after ``after``, in the schedule's time zone."""
    zone = _schedule_zone()
    local = after.astimezone(zone)
    year, month = local.year, local.month
    while True:
        candidate = datetime.combine(date(year, month, SNAPSHOT_SCHEDULE_DAY), SNAPSHOT_SCHEDULE_TIME, tzinfo=zone)
        if candidate > local:
            return candidate
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)


def _installed_at() -> datetime | None:
    """Persistent start of the installation: the first applied migration.

    Restarts and deployments add later migration rows only, so the first
    scheduled run derived from it does not move (#2922).
    """
    recorder = MigrationRecorder(connection)
    return recorder.migration_qs.order_by("applied").values_list("applied", flat=True).first()


def _format_run(run: datetime) -> str:
    return date_format(timezone.localtime(run, _schedule_zone()), "SHORT_DATETIME_FORMAT")


def _schedule_detail(now: datetime) -> str:
    """Schedule, time zone and next scheduled run of the default crontab."""
    schedule = _("Zeitplan laut Standard-Crontab: monatlich am %(day)s. um %(time)s Uhr (%(zone)s).") % {
        "day": SNAPSHOT_SCHEDULE_DAY,
        "time": SNAPSHOT_SCHEDULE_TIME.strftime("%H:%M"),
        "zone": settings.TIME_ZONE,
    }
    upcoming = _("Nächster geplanter Lauf: %(date)s.") % {"date": _format_run(next_snapshot_run(now))}
    return f"{schedule} {upcoming}"


def _initial_run_hint() -> str:
    return _(
        "Initiallauf nachholen: docker compose -f docker-compose.prod.yml run --rm maintenance "
        "create_statistics_snapshots --initial (Ops-Runbook § 3.2)."
    )


def _snapshot_checks() -> list[ComplianceCheck]:
    """Statistik-Snapshots — monatlicher Cron (1. des Monats)."""
    key, label = "snapshot_last_run", _("Statistik-Snapshots")
    entry = _latest(AuditLog.Action.SNAPSHOT_RUN_COMPLETED)
    now = _clock.now()
    schedule = _schedule_detail(now)
    if entry is None:
        installed_at = _installed_at()
        if installed_at is None:
            return [
                ComplianceCheck(
                    key=key,
                    label=label,
                    category=_CATEGORY,
                    status=ComplianceStatus.UNKNOWN,
                    message=_("Noch kein erfolgreicher Snapshot-Lauf. Der erste geplante Termin ist unbekannt."),
                    detail=schedule,
                    action_hint=_cron_action_hint(),
                )
            ]
        first_run = next_snapshot_run(installed_at)
        overdue = now >= first_run + SNAPSHOT_RUN_GRACE
        return [
            ComplianceCheck(
                key=key,
                label=label,
                category=_CATEGORY,
                status=ComplianceStatus.WARNING if overdue else ComplianceStatus.UNKNOWN,
                message=(
                    _("Erster geplanter Termin überschritten. Es gibt noch keinen erfolgreichen Snapshot-Lauf.")
                    if overdue
                    else _("Noch kein erfolgreicher Snapshot-Lauf.")
                ),
                detail=_("Erster geplanter Lauf nach der Installation: %(date)s. %(schedule)s")
                % {"date": _format_run(first_run), "schedule": schedule},
                action_hint=_cron_action_hint() if overdue else _initial_run_hint(),
            )
        ]
    age_days = (now - entry.timestamp).days
    detail = _("Letzter Lauf: %(timestamp)s. %(schedule)s") % {
        "timestamp": f"{entry.timestamp:%Y-%m-%d %H:%M}",
        "schedule": schedule,
    }
    if age_days <= 35:
        return [
            ComplianceCheck(
                key=key,
                label=label,
                category=_CATEGORY,
                status=ComplianceStatus.OK,
                message=_("Letzter Lauf vor %(age_days)s Tag(en).") % {"age_days": age_days},  # pragma: no mutate
                detail=detail,
            )
        ]
    if age_days <= 65:
        return [
            ComplianceCheck(
                key=key,
                label=label,
                category=_CATEGORY,
                status=ComplianceStatus.WARNING,
                message=_("Letzter Lauf vor %(age_days)s Tagen — Monats-Cron prüfen.")
                % {"age_days": age_days},  # pragma: no mutate
                detail=detail,
                action_hint=_("Cron muss monatlich laufen (1. des Monats)."),  # pragma: no mutate
            )
        ]
    return [
        ComplianceCheck(
            key=key,
            label=label,
            category=_CATEGORY,
            status=ComplianceStatus.CRITICAL,
            message=_("Letzter Lauf vor %(age_days)s Tagen — Cron ausgefallen?")
            % {"age_days": age_days},  # pragma: no mutate
            detail=detail,
            action_hint=_cron_action_hint(),
        )
    ]


def _breach_scan_checks() -> list[ComplianceCheck]:
    """Hourly breach scan: latest full outcome, then age of success."""
    key, label = "breach_scan_last_run", _("Breach-Detection-Scan")
    entry = _latest(AuditLog.Action.BREACH_SCAN_COMPLETED)
    if entry is None:
        return [
            ComplianceCheck(
                key=key,
                label=label,
                category=_CATEGORY,
                status=ComplianceStatus.UNKNOWN,
                message=_("Noch kein Breach-Scan — Cron lief vielleicht nie."),  # pragma: no mutate
                action_hint=_cron_action_hint(),
            )
        ]
    age = _age_hours(entry)
    detail = _("Letzter Scan: %(timestamp)s") % {"timestamp": f"{entry.timestamp:%Y-%m-%d %H:%M}"}
    if entry.detail["job_run"]["status"] == "failed":
        return [
            ComplianceCheck(
                key=key,
                label=label,
                category=_CATEGORY,
                status=ComplianceStatus.CRITICAL,
                message=_("Letzter vollständiger Breach-Scan fehlgeschlagen — cron-Logs und Zustellzeilen prüfen."),
                detail=detail,
                action_hint=_cron_action_hint(),
            )
        ]
    if age <= 3:
        return [
            ComplianceCheck(
                key=key,
                label=label,
                category=_CATEGORY,
                status=ComplianceStatus.OK,
                message=_("Letzter Scan vor %(age)sh.") % {"age": f"{age:.0f}"},  # pragma: no mutate
                detail=detail,
            )
        ]
    if age <= 24:
        return [
            ComplianceCheck(
                key=key,
                label=label,
                category=_CATEGORY,
                status=ComplianceStatus.WARNING,
                message=_("Letzter Scan vor %(age)sh — Cron prüfen.") % {"age": f"{age:.0f}"},  # pragma: no mutate
                detail=detail,
                action_hint=_("Cron muss stündlich laufen."),  # pragma: no mutate
            )
        ]
    return [
        ComplianceCheck(
            key=key,
            label=label,
            category=_CATEGORY,
            status=ComplianceStatus.CRITICAL,
            message=_("Letzter Scan vor %(age)sh — Cron ausgefallen?") % {"age": f"{age:.0f}"},  # pragma: no mutate
            detail=detail,
            action_hint=_cron_action_hint(),
        )
    ]


def _audit_chain_checks() -> list[ComplianceCheck]:
    """Audit-Ketten-Verifikation — taeglicher Cron 03:30 (Refs #1070, #1872).

    ``verify_audit_chain`` meldete einen gruenen Lauf bisher ausschliesslich
    ueber den Exit-Code an supercronic. Ob die HMAC-Kette des AuditLog
    ueberhaupt je geprueft wurde, war damit **nirgends** im System sichtbar —
    genau die Luecke aus #1872. Der Marker ``AUDIT_CHAIN_VERIFIED`` wird nur
    nach vollstaendig gruenem Lauf geschrieben; ein Tamper-Fund beendet den
    Command vorher. Ein alter Marker heisst also entweder „Cron aus" oder
    „Lauf bricht seit Tagen rot ab" — beides gehoert eskaliert.

    Bewusst nur Anzeige, **kein** Pruef-Button im Request: ein voller
    Kettendurchlauf skaliert mit der Zahl der AuditLog-Zeilen und liefe mit
    wachsender Kette in den Gateway-Timeout (siehe ``services/hubs.py``); eine
    Job-Queue gibt es im Projekt nicht.
    """
    key, label = "audit_chain_last_run", _("Audit-Ketten-Prüfung")
    entry = _latest(AuditLog.Action.AUDIT_CHAIN_VERIFIED)
    if entry is None:
        return [
            ComplianceCheck(
                key=key,
                label=label,
                category=_CATEGORY,
                status=ComplianceStatus.UNKNOWN,
                message=_("Noch keine Ketten-Prüfung — Cron lief vielleicht nie."),  # pragma: no mutate
                action_hint=_cron_action_hint(),
            )
        ]
    age = _age_hours(entry)
    detail = _("Letzte Prüfung: %(timestamp)s") % {"timestamp": f"{entry.timestamp:%Y-%m-%d %H:%M}"}
    if age <= ops_thresholds.AUDIT_CHAIN_WARN_HOURS:
        return [
            ComplianceCheck(
                key=key,
                label=label,
                category=_CATEGORY,
                status=ComplianceStatus.OK,
                message=_("Letzte Prüfung vor %(age)sh.") % {"age": f"{age:.0f}"},  # pragma: no mutate
                detail=detail,
            )
        ]
    if age <= ops_thresholds.AUDIT_CHAIN_CRITICAL_HOURS:
        return [
            ComplianceCheck(
                key=key,
                label=label,
                category=_CATEGORY,
                status=ComplianceStatus.WARNING,
                message=_("Letzte Prüfung vor %(age)sh — ein Tageslauf fehlt.")
                % {"age": f"{age:.0f}"},  # pragma: no mutate
                detail=detail,
                action_hint=_cron_action_hint(),
            )
        ]
    return [
        ComplianceCheck(
            key=key,
            label=label,
            category=_CATEGORY,
            status=ComplianceStatus.CRITICAL,
            message=_("Letzte Prüfung vor %(age)sh — Cron aus oder Lauf bricht rot ab.")
            % {"age": f"{age:.0f}"},  # pragma: no mutate
            detail=detail,
            action_hint=_cron_action_hint(),
        )
    ]
