"""Rendering and access checks for the leadership and system layouts."""

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import DocumentType, Event, PersonalDashboardLayout


@pytest.mark.django_db
def test_lead_renders_only_selected_widgets_in_saved_order(client, lead_user):
    client.force_login(lead_user)

    PersonalDashboardLayout.objects.create(
        owner=lead_user,
        facility=lead_user.facility,
        widgets=["storage", "quick_templates", "statistics", "deletion_requests"],
    )
    response = client.get(reverse("core:dashboard"))

    assert response.status_code == 200
    content = response.content.decode()
    template_index = content.index('data-testid="dashboard-quick-templates"')
    assert content.index('data-testid="lead-dashboard-storage"') < template_index
    assert template_index < content.index('data-testid="card-last-snapshot"')
    assert content.index('data-testid="card-last-snapshot"') < content.index('data-testid="card-deletion-requests"')
    assert 'data-testid="card-retention-proposals"' not in content


@pytest.mark.django_db
def test_lead_sees_active_bans_with_no_widgets(client, lead_user, facility, client_identified):
    ban_type = DocumentType.objects.create(
        facility=facility,
        name="Hausverbot",
        system_type=DocumentType.SystemType.BAN,
        min_contact_stage="identified",
    )
    Event.objects.create(
        facility=facility,
        client=client_identified,
        document_type=ban_type,
        occurred_at=timezone.now(),
        data_json={"aktiv": True},
    )
    client.force_login(lead_user)

    PersonalDashboardLayout.objects.create(owner=lead_user, facility=facility, widgets=[])
    response = client.get(reverse("core:dashboard"))

    assert response.status_code == 200
    content = response.content.decode()
    assert 'data-testid="zeitstrom-ban-row"' in content
    assert reverse("core:dashboard_layout") in content
    assert 'data-testid="lead-dashboard-storage"' not in content


@pytest.mark.django_db
def test_system_dashboard_renders_only_selected_widgets_in_saved_order(client, super_admin_user):
    client.force_login(super_admin_user)

    PersonalDashboardLayout.objects.create(owner=super_admin_user, widgets=["system_audit", "system_health"])
    response = client.get(reverse("core:system_dashboard"))

    assert response.status_code == 200
    content = response.content.decode()
    assert content.index('data-testid="system-audit-activity-card"') < content.index('data-testid="system-health-card"')
    assert 'data-testid="system-cron-card"' not in content
