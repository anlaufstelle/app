from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import AuditLog


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("critical", "expected"), [("system", AuditLog.Action.LOGIN_FAILED), ("compliance", AuditLog.Action.MFA_FAILED)]
)
def test_critical_audit_filters_use_the_matching_group_and_rolling_day(client, super_admin_user, critical, expected):
    now = timezone.now()
    for age in (25, 23):
        for action in (AuditLog.Action.LOGIN_FAILED, AuditLog.Action.MFA_FAILED):
            AuditLog.objects.create(
                action=action, timestamp=now - timedelta(hours=age), target_type="Test", target_id=str(age)
            )
    client.force_login(super_admin_user)
    response = client.get(reverse("core:system_audit_list"), {"critical": critical, "hours": "24"})
    assert response.status_code == 200
    assert [entry.action for entry in response.context["page_obj"].object_list] == [expected]
    assert f"critical={critical}&amp;hours=24" in response.content.decode()
