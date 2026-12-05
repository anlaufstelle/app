"""Tests for SystemComplianceView (Refs #919)."""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import patch

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import Settings
from core.services.compliance import ComplianceCheck, ComplianceStatus
from core.services.compliance._types import ComplianceCategory
from tests.test_a11y_board_navigation import TreeParser


@pytest.fixture
def make_check():
    """Factory: ein ``ComplianceCheck`` mit Defaults."""

    def _make(
        key="k",
        label="L",
        category=ComplianceCategory.SYSTEM,
        status=ComplianceStatus.OK,
        message="m",
        detail=None,
        hint=None,
    ):
        return ComplianceCheck(
            key=key,
            label=label,
            category=category,
            status=status,
            message=message,
            detail=detail,
            action_hint=hint,
        )

    return _make


@pytest.mark.django_db
class TestSystemComplianceAccess:
    """Refs #919: Access-Pattern wie alle /system/-Views."""

    def test_anonymous_redirected_to_login(self, client):
        url = reverse("core:system_compliance")
        response = client.get(url)
        # 302 zum Login (oder 403, je nach Middleware-Reihenfolge).
        assert response.status_code in (302, 403)

    def test_facility_admin_forbidden(self, client, admin_user):
        client.force_login(admin_user)
        url = reverse("core:system_compliance")
        response = client.get(url)
        assert response.status_code == 403

    def test_super_admin_can_access(self, client, super_admin_user):
        client.force_login(super_admin_user)
        url = reverse("core:system_compliance")
        response = client.get(url)
        assert response.status_code == 200


@pytest.mark.django_db
class TestSystemComplianceRender:
    def test_renders_summary_counts(self, client, super_admin_user, make_check):
        client.force_login(super_admin_user)
        fake_checks = [
            make_check(key="ok1", status=ComplianceStatus.OK),
            make_check(key="ok2", status=ComplianceStatus.OK),
            make_check(key="warn1", status=ComplianceStatus.WARNING),
            make_check(key="crit1", status=ComplianceStatus.CRITICAL),
            make_check(key="unk1", status=ComplianceStatus.UNKNOWN),
        ]
        with patch("core.views.system.compliance.aggregate_checks", return_value=fake_checks):
            response = client.get(reverse("core:system_compliance"))
        assert response.status_code == 200
        content = response.content.decode("utf-8")
        assert "compliance-summary" in content
        assert "<strong>2</strong>" in content
        assert "compliance-group-system" in content

    def test_renders_check_label_and_message(self, client, super_admin_user, make_check):
        client.force_login(super_admin_user)
        fake_checks = [
            make_check(
                key="db_role_app_nosuperuser",
                label="App-DB-Rolle NOSUPERUSER",
                category=ComplianceCategory.DATABASE,
                status=ComplianceStatus.OK,
                message="Korrekt konfiguriert.",
                detail="anlaufstelle: rolsuper=False",
            )
        ]
        with patch("core.views.system.compliance.aggregate_checks", return_value=fake_checks):
            response = client.get(reverse("core:system_compliance"))
        content = response.content.decode("utf-8")
        assert "App-DB-Rolle NOSUPERUSER" in content
        assert "Korrekt konfiguriert." in content
        assert "anlaufstelle: rolsuper=False" in content
        assert 'data-status="ok"' in content

    def test_renders_action_hint_for_warning(self, client, super_admin_user, make_check):
        client.force_login(super_admin_user)
        fake_checks = [
            make_check(
                key="x",
                status=ComplianceStatus.WARNING,
                message="Ist warnig",
                hint="Backup-Cron pruefen.",
            )
        ]
        with patch("core.views.system.compliance.aggregate_checks", return_value=fake_checks):
            response = client.get(reverse("core:system_compliance"))
        content = response.content.decode("utf-8")
        assert "Backup-Cron pruefen." in content

    def test_categories_in_expected_order(self, client, super_admin_user, make_check):
        """Datenbank kommt vor Backup, Audit kommt vor System."""
        client.force_login(super_admin_user)
        fake_checks = [
            make_check(key="a", category=ComplianceCategory.SYSTEM),
            make_check(key="b", category=ComplianceCategory.DATABASE),
            make_check(key="c", category=ComplianceCategory.AUDIT),
            make_check(key="d", category=ComplianceCategory.BACKUP),
        ]
        with patch("core.views.system.compliance.aggregate_checks", return_value=fake_checks):
            response = client.get(reverse("core:system_compliance"))
        content = response.content.decode("utf-8")
        db_pos = content.find("compliance-group-database")
        backup_pos = content.find("compliance-group-backup")
        audit_pos = content.find("compliance-group-audit")
        system_pos = content.find("compliance-group-system")
        # _CATEGORY_ORDER: Datenbank, Backup, Virus-Scan, Retention, Hintergrundjobs, MFA, Audit, System
        assert 0 <= db_pos < backup_pos < audit_pos < system_pos

    def test_hintergrundjobs_category_renders_after_retention(self, client, super_admin_user, make_check):
        """Refs #794: Kategorie 'Hintergrundjobs' erscheint zwischen Retention und MFA."""
        client.force_login(super_admin_user)
        fake_checks = [
            make_check(key="mfa1", category=ComplianceCategory.MFA),
            make_check(key="job1", category=ComplianceCategory.BACKGROUND_JOBS),
            make_check(key="ret1", category=ComplianceCategory.RETENTION),
        ]
        with patch("core.views.system.compliance.aggregate_checks", return_value=fake_checks):
            response = client.get(reverse("core:system_compliance"))
        content = response.content.decode("utf-8")
        ret_pos = content.find("compliance-group-retention")
        jobs_pos = content.find("compliance-group-background_jobs")
        mfa_pos = content.find("compliance-group-mfa")
        assert 0 <= ret_pos < jobs_pos < mfa_pos

    def test_writes_audit_log_on_access(self, client, super_admin_user):
        from core.models import AuditLog

        client.force_login(super_admin_user)
        before = AuditLog.objects.filter(action=AuditLog.Action.SYSTEM_VIEW).count()
        client.get(reverse("core:system_compliance"))
        after = AuditLog.objects.filter(action=AuditLog.Action.SYSTEM_VIEW).count()
        assert after == before + 1
        entry = AuditLog.objects.filter(action=AuditLog.Action.SYSTEM_VIEW).latest("timestamp")
        assert entry.target_type == "SystemComplianceView"

    @pytest.mark.parametrize(
        ("days_since_installation", "status", "message"),
        [
            (0, "unknown", "Noch kein erfolgreicher Snapshot-Lauf."),
            (40, "warning", "Erster geplanter Termin überschritten. Es gibt noch keinen erfolgreichen Snapshot-Lauf."),
        ],
    )
    def test_renders_the_missing_first_snapshot_run(
        self, client, super_admin_user, days_since_installation, status, message
    ):
        """Refs #2922: exercise both states without touching the browser suite's shared database."""
        client.force_login(super_admin_user)
        installed_at = timezone.now() - timedelta(days=days_since_installation)
        with patch("core.services.compliance.cron._installed_at", return_value=installed_at):
            response = client.get(reverse("core:system_compliance"))

        assert response.status_code == 200
        page = TreeParser(response.content.decode()).root
        card = page.find(".//*[@data-testid='compliance-check-snapshot_last_run']")
        assert card is not None
        assert card.get("data-status") == status
        text = " ".join(card.itertext())
        assert message in text
        assert "Erster geplanter Lauf nach der Installation" in text
        assert "monatlich am 1. um 04:00 Uhr (Europe/Berlin)" in text
        assert ("create_statistics_snapshots --initial" in text) == (status == "unknown")

    def test_renders_unlimited_audit_retention_warning(
        self,
        client,
        super_admin_user,
        facility,
    ):
        Settings.objects.create(facility=facility, auditlog_retention_months=0)
        client.force_login(super_admin_user)

        response = client.get(reverse("core:system_compliance"))

        assert response.status_code == 200
        content = response.content.decode("utf-8")
        assert "Audit-Log unbegrenzt" in content
        assert facility.name in content
        assert 'data-status="warning"' in content


@pytest.mark.django_db
def test_unknown_category_renders_visible_fallback(client, super_admin_user, make_check):
    client.force_login(super_admin_user)
    checks = [make_check(key="future", category="future_category", message="Visible card")]
    with patch("core.views.system.compliance.aggregate_checks", return_value=checks):
        response = client.get(reverse("core:system_compliance"))
    assert response.status_code == 200
    content = response.content.decode()
    assert 'data-testid="compliance-group-future_category"' in content
    assert ">future_category</h2>" in content
    assert "Visible card" in content
