"""The own profile shows a system account no records of a facility (Refs #3330).

The role has no access to tasks, contacts and persons; their pages answer with
HTTP 403. The profile of a system account without a facility is empty there
(Refs #975). An assigned facility must not change that: the titles would be
shown without an entry in the read log.
"""

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import AuditLog, Event, RecentClientVisit, User, WorkItem
from tests.test_rls_functional import as_rls_role, rls_test_role  # noqa: F401

pytestmark = pytest.mark.django_db
TITLE = "Synthetic open task"
DONE_TITLE = "Synthetic finished task"


@pytest.fixture(params=["assigned", "promoted"])
def system_account(request, facility, client_identified, doc_type_contact):
    """Records of the account in its facility; ``promoted`` had them before it became a system account."""
    role = User.Role.STAFF if request.param == "promoted" else User.Role.SUPER_ADMIN
    user = User.objects.create_user(username="profile-system-account", role=role, facility=facility)
    common = {"facility": facility, "client": client_identified, "created_by": user, "assigned_to": user}
    WorkItem.objects.create(title=TITLE, status=WorkItem.Status.OPEN, **common)
    WorkItem.objects.create(title=DONE_TITLE, status=WorkItem.Status.DONE, completed_at=timezone.now(), **common)
    Event.objects.create(
        facility=facility,
        client=client_identified,
        document_type=doc_type_contact,
        occurred_at=timezone.now(),
        data_json={},
        created_by=user,
    )
    RecentClientVisit.objects.create(user=user, client=client_identified, facility=facility)
    if request.param == "promoted":
        user.role = User.Role.SUPER_ADMIN
        user.save()
    return user


def test_the_profile_of_a_system_account_shows_no_facility_records(
    client,
    system_account,
    client_identified,
    rls_test_role,  # noqa: F811
):
    client.force_login(system_account)
    task = WorkItem.objects.get(title=TITLE)
    with as_rls_role(rls_test_role):
        assert client.get(reverse("core:workitem_detail", args=[task.pk])).status_code == 403
        response = client.get(reverse("core:account_profile"))
    assert response.status_code == 200
    html = response.content.decode()
    shown = [text for text in (TITLE, DONE_TITLE, client_identified.pseudonym) if text in html]
    logged = AuditLog.objects.filter(user=system_account).values_list("action", flat=True)
    assert shown == [], f"read log: {sorted(set(logged))}"
    assert set(response.context["stats"].values()) == {0}
    assert list(response.context["recent_events"]) == []


def test_a_facility_account_keeps_its_profile(client, staff_user, facility, client_identified):
    WorkItem.objects.create(
        title=TITLE, facility=facility, client=client_identified, created_by=staff_user, assigned_to=staff_user
    )
    client.force_login(staff_user)
    response = client.get(reverse("core:account_profile"))
    assert TITLE in response.content.decode()
    assert response.context["stats"]["my_open_tasks"] == 1
