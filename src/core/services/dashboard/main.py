"""Rollenbezogene Arbeitszentrale (Refs #920).

Service-Layer fuer die vier rollenspezifischen Landingpages: Fachkraft/
Assistent, Leitung, Facility-Admin, Super-Admin. Pro Rolle eine Funktion
``..._dashboard_context(user, facility)`` (Super-Admin ohne Facility), die
einen Dict-Context mit Counts/Listen liefert. Keine neuen Modelle — nur
bestehende Daten verdichtet aggregiert.
"""

from __future__ import annotations

from datetime import timedelta

from django.db.models import Count, Exists, OuterRef, Q
from django.utils import timezone
from django.utils.translation import gettext as _

from core.models import (
    AuditLog,
    EncryptedTOTPDevice,
    Facility,
    RetentionProposal,
    Settings,
    StatisticsSnapshot,
    User,
    WorkItem,
)
from core.modules import module_enabled
from core.services.audit.filters import SYSTEM_CRITICAL_ACTIONS
from core.services.file_vault.quota import facility_storage_usage, storage_warning
from core.services.review_counts import PendingReviewCounts
from core.services.user_access import manageable_users
from core.services.workitem_visibility import workitems_for_read


def zeitstrom_workitem_counts(user, facility, *, today=None) -> dict[str, int]:
    """Read the team total and strictly assigned personal counters together."""
    today = today or timezone.localdate()
    return (
        workitems_for_read(facility)
        .filter(status__in=[WorkItem.Status.OPEN, WorkItem.Status.IN_PROGRESS])
        .aggregate(
            total_open=Count("id"),
            my_open=Count("id", filter=Q(assigned_to=user)),
            my_overdue=Count("id", filter=Q(assigned_to=user, due_date__lt=today)),
        )
    )


def lead_dashboard_context(user, facility, *, pending: PendingReviewCounts | None = None) -> dict:
    """Daten fuer die Leitungs-Arbeitszentrale.

    Karten: ausstehende Loeschantraege, Retention-Vorschlaege, juengste
    Statistik-Snapshots, Speicherbelegung der Einrichtung (Refs #2129).
    Legal Holds bleiben reines Superadmin-Werkzeug
    (``system_legal_hold_list``, ``SuperAdminRequiredMixin``) — die frueher
    hier mitgelieferte ``active_legal_holds``-Kachel war fuer die Leitung
    hinter dem #1735-Guard immer unsichtbar und ist entfernt (Refs #1759).
    """
    pending = pending if pending is not None else PendingReviewCounts(facility)

    pending_retention_proposals = (
        RetentionProposal.objects.for_facility(facility).filter(status=RetentionProposal.Status.PENDING).count()
    )

    # Refs #2425: a deletion run also writes the running month's row (it holds
    # the counts of deleted events until the month-end snapshot run); the card
    # names the latest completed month.
    today = timezone.localdate()
    last_snapshot = (
        StatisticsSnapshot.objects.for_facility(facility)
        .filter(Q(year__lt=today.year) | Q(year=today.year, month__lt=today.month))
        .order_by("-year", "-month")
        .first()
    )

    # Refs #2129: Die Leitung hat eine eigene Arbeitszentrale — der
    # Verwaltungs-Hub mit derselben Zahl ist ``FacilityAdminRequiredMixin`` und
    # fuer sie unerreichbar. Ohne diese Karte erfuehre sie von einem vollen
    # Kontingent erst, wenn eine Fachkraft eine Datei nicht mehr hochladen kann.
    storage_usage = facility_storage_usage(facility) if module_enabled(facility, "file_vault") else None

    return {
        "pending_deletion_requests": pending.deletions,
        "pending_retention_proposals": pending_retention_proposals,
        "last_snapshot": last_snapshot,
        "storage_usage": storage_usage,
        # Refs #2129: Der Warnzustand darf nicht allein an der
        # Textfarbe haengen (WCAG 1.4.1) — derselbe Satz wie in der
        # Warnliste der Anwendungsbetreuung, aus einer Quelle.
        "storage_warning": storage_warning(storage_usage) if storage_usage else None,
    }


def facility_admin_dashboard_context(user, facility) -> dict:
    """Daten fuer die Facility-Admin-Arbeitszentrale.

    Karten: User ohne MFA, Settings-Warnungen (z.B. MFA nicht erzwungen,
    keine K-Anon), aktive Login-Lockouts.
    """
    # Refs #1816: Die Pruefung auf ein bestaetigtes TOTP-Device laeuft als
    # Subquery mit, statt je Nutzer die Python-Property
    # ``User.has_confirmed_totp_device`` zu befragen — die kostete eine eigene
    # Query pro aktivem Nutzer (N+1 auf einer Seite, die jede Leitung bei jedem
    # Aufruf von /administration/ sieht).
    users_qs = (
        manageable_users(facility)
        .filter(is_active=True)
        .annotate(has_totp=Exists(EncryptedTOTPDevice.objects.filter(user=OuterRef("pk"), confirmed=True)))
    )
    users_without_mfa = users_qs.filter(has_totp=False).count()

    warnings: list[str] = []
    try:
        settings_obj = facility.settings
    except Settings.DoesNotExist:
        settings_obj = None
    if settings_obj is None:
        warnings.append(_("Keine Settings konfiguriert — bitte initial einrichten."))
    else:
        if not settings_obj.mfa_enforced_facility_wide:
            warnings.append(
                _("MFA-Pflicht (2FA) ist einrichtungsweit nicht aktiv — Login bleibt ohne zweiten Faktor möglich.")
            )
        if not settings_obj.retention_use_k_anonymization:
            warnings.append(
                _(
                    "K-Anonymisierung ist deaktiviert — Löschlauf entfernt Datensätze hart. "
                    "Falls Statistik-Erhalt gewünscht, in Settings aktivieren."
                )
            )

    # Refs #2129: Die Warnung haengt sich in die bestehende Liste statt eine
    # eigene UI-Sektion zu bauen — der orange Banner in ``verwaltung.html`` ist
    # bereits die Stelle, an der die Anwendungsbetreuung Konfigurationsprobleme
    # sieht. Bewusst nur bei erreichter Schwelle: eine Dauerwarnung ist keine.
    storage_usage = facility_storage_usage(facility) if module_enabled(facility, "file_vault") else None
    quota_warning = storage_warning(storage_usage) if storage_usage else None
    if quota_warning:
        warnings.append(quota_warning)

    return {
        "users_without_mfa": users_without_mfa,
        "users_total": users_qs.count(),
        "settings_warnings": warnings,
        "storage_usage": storage_usage,
    }


def super_admin_dashboard_context(user) -> dict:
    """Daten fuer die Super-Admin-Arbeitszentrale.

    Cross-Facility: Anzahl Einrichtungen, juengste Audit-Ereignisse
    (24 h), kritische Audit-Aktionen.
    """
    cutoff = timezone.now() - timedelta(hours=24)
    recent_audit_events_count = AuditLog.objects.filter(timestamp__gte=cutoff).count()

    critical_events = AuditLog.objects.filter(timestamp__gte=cutoff, action__in=SYSTEM_CRITICAL_ACTIONS)

    return {
        "facilities_count": Facility.objects.count(),
        "users_total": User.objects.filter(is_active=True).count(),
        "recent_audit_events_count": recent_audit_events_count,
        "critical_recent": critical_events.count(),
        "critical_audit_events": critical_events.order_by("-timestamp", "-pk")[:5],
    }
