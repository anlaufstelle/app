"""Multi-word search in the audit admin of a facility (Refs #3316).

Each word of the search has to match one field, as in Django's admin
search, and the name of an account the facility may not see matches no
word.
"""

import pytest

from core.models import AuditLog, User
from tests.test_rls_functional import as_rls_role, rls_test_role  # noqa: F401

pytestmark = pytest.mark.django_db
A = AuditLog.Action
URL = "/admin-mgmt/core/auditlog/"


def _row(user, facility, target_type):
    return AuditLog.objects.create(
        action=A.EXPORT, user=user, facility=facility, target_type=target_type, target_id="1", detail={}
    )


def _found(client, term):
    response = client.get(URL, {"q": term})
    assert response.status_code == 200
    return {entry.pk for entry in response.context["cl"].result_list}


def test_words_match_across_fields_and_hidden_names_match_none(
    client,
    facility,
    admin_user,
    super_admin_user,
    rls_test_role,  # noqa: F811
):
    lena = User.objects.create_user(username="lena-search", role=User.Role.STAFF, facility=facility)
    system = User.objects.create_user(username="private-system-search", role=User.Role.SUPER_ADMIN, facility=facility)
    lena_client = _row(lena, facility, "Client")
    lena_event = _row(lena, facility, "Event")
    system_client = _row(system, facility, "Client")

    client.force_login(admin_user)
    with as_rls_role(rls_test_role):
        assert _found(client, "lena-search Client") == {lena_client.pk}
        assert _found(client, "\"lena-search\" 'Event'") == {lena_event.pk}
        assert _found(client, "Client") == {lena_client.pk, system_client.pk}
        assert _found(client, "private-system-search Client") == set()
        assert _found(client, "private-system-search") == set()
        assert _found(client, "lena-search Settings") == set()

    client.force_login(super_admin_user)
    with as_rls_role(rls_test_role):
        assert _found(client, "private-system-search Client") == {system_client.pk}
