"""The login lockout must trigger under the runtime role (Refs #3029).

``is_locked`` runs before ``auth_login`` in a request that
``FacilityScopeMiddleware`` registered as anonymous, so the session variables
are empty and the RLS policy hides the account's LOGIN_FAILED rows from a
NOSUPERUSER/NOBYPASSRLS role. The default test role bypasses RLS and never
sees this.
"""

import pytest

from core.models import AuditLog, User
from core.services.security import LOCKOUT_THRESHOLD
from tests.test_rls_functional import (  # noqa: F401
    as_rls_role,
    facility_a_with_data,
    rls_test_role,
)


@pytest.mark.django_db(transaction=True)
@pytest.mark.postgres
class TestLoginLockoutUnderProdRole:
    def test_correct_password_is_refused_when_locked(
        self,
        client,
        rls_test_role,  # noqa: F811
        facility_a_with_data,  # noqa: F811
    ):
        ip = "203.0.113.40"
        user = User.objects.create_user(
            username="rls-lockout",
            password="Richtig!Passw0rd",
            role=User.Role.STAFF,
            facility=facility_a_with_data,
        )
        for _ in range(LOCKOUT_THRESHOLD):
            AuditLog.objects.create(
                facility=facility_a_with_data,
                user=user,
                action=AuditLog.Action.LOGIN_FAILED,
                ip_address=ip,
                detail={"username": user.username},
            )

        with as_rls_role(rls_test_role, facility_id="") as cur:
            response = client.post(
                "/login/",
                {"username": user.username, "password": "Richtig!Passw0rd"},
                REMOTE_ADDR=ip,
            )
            # The elevated read must not stay on the connection.
            cur.execute("SELECT current_setting('app.is_super_admin', true)")
            leaked = cur.fetchone()[0]

        assert response.status_code == 200
        assert response.wsgi_request.user.is_anonymous
        assert AuditLog.objects.filter(
            user=user,
            action=AuditLog.Action.LOGIN_FAILED,
            detail__reason="locked",
        ).exists()
        assert leaked != "true"
