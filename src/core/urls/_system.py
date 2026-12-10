"""System-Bereich-Routen (``/system/…``, super_admin/installations-weit).

Ausgelagert aus ``core/urls.py`` (Refs #1835): eigenes Untermodul statt
Namespace — ``include("core.urls._system")`` ohne eigenes ``app_name`` haengt
diese Patterns namensraum-frei unter den einen ``core:``-Namespace aus
``core/urls/__init__.py`` ein, damit jedes ``{% url "core:…" %}`` unveraendert
bleibt.
"""

from django.urls import path

from core.views.system import (
    SystemAuditLogDetailView,
    SystemAuditLogExportView,
    SystemAuditLogListView,
    SystemComplianceView,
    SystemDashboardView,
    SystemLegalHoldListView,
    SystemLockoutListView,
    SystemMaintenanceView,
    SystemOrganizationView,
    SystemRetentionView,
    SystemUnlockView,
    SystemVVTView,
)
from core.views.system.audit_chain import SystemAuditChainAcknowledgeView, SystemAuditChainView
from core.views.system.legal_holds import SystemLegalHoldDismissView

urlpatterns = [
    path(
        "system/legal-holds/<uuid:pk>/dismiss/", SystemLegalHoldDismissView.as_view(), name="system_legal_hold_dismiss"
    ),
    # System (super_admin / installations-weit, Refs #867)
    path("system/", SystemDashboardView.as_view(), name="system_dashboard"),
    path("system/audit/", SystemAuditLogListView.as_view(), name="system_audit_list"),
    path("system/audit/<uuid:pk>/", SystemAuditLogDetailView.as_view(), name="system_audit_detail"),
    # Refs #873: AuditLog-Export (CSV/JSON via ?format=...).
    path("system/audit/export/", SystemAuditLogExportView.as_view(), name="system_audit_export"),
    # Refs #3035: chain breaks and their acknowledgement (sudo).
    path("system/audit/chain/", SystemAuditChainView.as_view(), name="system_audit_chain"),
    path(
        "system/audit/chain/acknowledge/",
        SystemAuditChainAcknowledgeView.as_view(),
        name="system_audit_chain_acknowledge",
    ),
    path("system/organization/", SystemOrganizationView.as_view(), name="system_organization"),
    # Refs #872: Sperrkonten-Uebersicht + Unlock-Button.
    path("system/lockouts/", SystemLockoutListView.as_view(), name="system_lockout_list"),
    path("system/lockouts/unlock/", SystemUnlockView.as_view(), name="system_unlock"),
    # Refs #874: Wartungsmodus-Toggle.
    path("system/maintenance/", SystemMaintenanceView.as_view(), name="system_maintenance"),
    # Refs #875: Cross-Facility-Retention.
    path("system/retention/", SystemRetentionView.as_view(), name="system_retention"),
    # Refs #876: Verzeichnis Verarbeitungstaetigkeiten (Art. 30).
    path("system/processing-records/", SystemVVTView.as_view(), name="system_vvt"),
    # Refs #877: Cross-Facility-Legal-Holds.
    path("system/legal-holds/", SystemLegalHoldListView.as_view(), name="system_legal_hold_list"),
    # Refs #919: Compliance-Dashboard (DB-Rollen, Backup, ClamAV, Retention, MFA, Audit-Events).
    path("system/compliance/", SystemComplianceView.as_view(), name="system_compliance"),
]
