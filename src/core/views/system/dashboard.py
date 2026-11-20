"""SystemDashboardView — Cross-Facility-Dashboard fuer super_admin."""

from django.utils.decorators import method_decorator
from django.views.decorators.http import require_http_methods
from django.views.generic import TemplateView

import core.services.system.health as system_health
from core.models import AuditLog, Facility, Organization
from core.models.user import User
from core.services.compliance import ComplianceStatus, operations_job_checks
from core.services.dashboard import super_admin_dashboard_context
from core.services.dashboard.layout import dashboard_widgets
from core.views.system.mixins import SystemAuditMixin


@method_decorator(require_http_methods(["GET", "HEAD", "OPTIONS"]), name="dispatch")
class SystemDashboardView(SystemAuditMixin, TemplateView):
    """Cross-facility-Dashboard fuer super_admin.

    Zeigt die Organisation, alle Einrichtungen sowie Cross-Facility-Counts
    (User pro Rolle, AuditLog-Total). Der View ist Read-Only — Mutationen
    laufen weiterhin ueber das Django-Admin (``/admin-mgmt/``).
    """

    template_name = "core/system/dashboard.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        widgets = dashboard_widgets(self.request.user, None)
        context["dashboard_widgets"] = widgets

        if "system_organization" in widgets:
            context["organization"] = Organization.objects.first()
        if "system_facilities" in widgets:
            context["facilities"] = Facility.objects.select_related("organization").order_by("name")
        if "system_roles" in widgets:
            context["role_counts"] = [
                {"value": value, "label": label, "count": User.objects.filter(role=value).count()}
                for value, label in User.Role.choices
            ]

        if "system_health" in widgets:
            pending = system_health.pending_migrations()
            context["health"] = {
                "db": system_health.check_database(),
                "migrations_pending": pending,
                "migrations_pending_count": len(pending),
                "disk": system_health.disk_usage(),
                "backup": system_health.last_backup_info(),
                "versions": system_health.app_versions(),
            }
        if "system_jobs" in widgets:
            context["cron_jobs"] = _cron_job_summary()

        if {"critical_events", "system_audit", "system_counts"}.intersection(widgets):
            audit_activity = super_admin_dashboard_context(user=self.request.user)
            context.update(
                facilities_count=audit_activity["facilities_count"],
                users_active=audit_activity["users_total"],
                recent_audit_events_count=audit_activity["recent_audit_events_count"],
                critical_recent=audit_activity["critical_recent"],
                critical_audit_events=audit_activity["critical_audit_events"],
            )
        elif "system_organization" in widgets:
            context["facilities_count"] = Facility.objects.count()

        if "system_counts" in widgets:
            context["total_users"] = User.objects.count()
            context["auditlog_total"] = AuditLog.objects.count()
        return context


def _cron_job_summary() -> dict:
    """Refs #977: kompakte Aggregat-Sicht der Hintergrundjob-Last-Run-Checks.

    Buendelt die Cron-Checks aus :func:`core.services.compliance.
    operations_job_checks` und liefert pro Status einen Zaehler plus den
    schlechtesten Gesamt-Status fuer die Ampel auf der /system/-Uebersicht.

    Refs #1872: bewusst die **Betriebssicht** und nicht ``cron_job_checks()``
    — ein fehlendes Backup ist hier eine Warnung (der Host-Cron wurde nie
    eingerichtet), waehrend es auf ``/health/`` ``unknown`` bleiben muss.
    """
    checks = operations_job_checks()
    counts = {status.value: 0 for status in ComplianceStatus}
    for check in checks:
        counts[check.status.value] += 1

    # Worst-Status nach Prioritaet (critical > warning > unknown > ok) —
    # bestimmt die Farbe des Gesamt-Indikators.
    if counts[ComplianceStatus.CRITICAL.value]:
        worst = ComplianceStatus.CRITICAL.value
    elif counts[ComplianceStatus.WARNING.value]:
        worst = ComplianceStatus.WARNING.value
    elif counts[ComplianceStatus.UNKNOWN.value]:
        worst = ComplianceStatus.UNKNOWN.value
    else:
        worst = ComplianceStatus.OK.value

    return {
        "checks": checks,
        "total": len(checks),
        "ok": counts[ComplianceStatus.OK.value],
        # „ueberfaellig" = warning + critical (ein Job laeuft nicht wie erwartet).
        "overdue": counts[ComplianceStatus.WARNING.value] + counts[ComplianceStatus.CRITICAL.value],
        "unknown": counts[ComplianceStatus.UNKNOWN.value],
        "worst": worst,
    }
