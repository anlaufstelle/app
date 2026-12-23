"""The start page of the administration names accounts by the shared rule (Refs #3330).

Django stores the name of an edited object with every entry of "Recent
actions". An account that becomes a system account later keeps its name there.
"""

import pytest
from django.contrib.admin.models import CHANGE, LogEntry
from django.contrib.contenttypes.models import ContentType
from django.db import connection
from django.test.utils import CaptureQueriesContext

from core.models import User
from tests.test_rls_functional import as_rls_role, rls_test_role  # noqa: F401

pytestmark = pytest.mark.django_db
HIDDEN = "Private Hidden Person"
COLLEAGUE = "Visible Colleague"
PAGES = ["/admin-mgmt/", "/admin-mgmt/core/"]


def _record(actor, target):
    LogEntry.objects.create(
        user=actor,
        content_type=ContentType.objects.get_for_model(type(target)),
        object_id=str(target.pk),
        object_repr=str(target)[:200],
        action_flag=CHANGE,
        change_message="[]",
    )


@pytest.fixture
def accounts(facility, admin_user, client_identified):
    """Accounts and a person the facility administrator has edited; one account is promoted afterwards."""
    promoted, colleague = (
        User.objects.create_user(username=name, display_name=display, role=User.Role.STAFF, facility=facility)
        for name, display in (("private-hidden-name", HIDDEN), ("visible-colleague", COLLEAGUE))
    )
    for target in (promoted, colleague, client_identified):
        _record(admin_user, target)
    promoted = User.objects.get(pk=promoted.pk)
    promoted.role = User.Role.SUPER_ADMIN
    promoted.save()
    return promoted, colleague


@pytest.mark.parametrize("path", PAGES)
def test_recent_actions_do_not_name_an_account_promoted_later(
    client,
    accounts,
    admin_user,
    client_identified,
    rls_test_role,  # noqa: F811
    path,
):
    client.force_login(admin_user)
    with as_rls_role(rls_test_role):
        response = client.get(path)
    assert response.status_code == 200
    html = response.content.decode()
    assert HIDDEN not in html
    if path == PAGES[0]:
        # The other actions stay in the list.
        assert COLLEAGUE in html
        assert client_identified.pseudonym in html


def test_hidden_actions_do_not_take_the_place_of_visible_ones(
    client,
    accounts,
    admin_user,
    facility,
    rls_test_role,  # noqa: F811
):
    """The list has 20 places; entries on the promoted account must not use them up."""
    promoted, _colleague = accounts
    for _ in range(20):
        entry = LogEntry.objects.filter(object_id=str(promoted.pk)).first()
        entry.pk = None
        entry.save(force_insert=True)
    client.force_login(admin_user)
    with as_rls_role(rls_test_role):
        html = client.get(PAGES[0]).content.decode()
    assert HIDDEN not in html
    assert COLLEAGUE in html


def test_system_administrators_keep_every_name(
    client,
    accounts,
    super_admin_user,
    rls_test_role,  # noqa: F811
):
    for account in accounts:
        _record(super_admin_user, account)
    client.force_login(super_admin_user)
    with as_rls_role(rls_test_role):
        html = client.get(PAGES[0]).content.decode()
    assert HIDDEN in html
    assert COLLEAGUE in html


@pytest.mark.parametrize("change", ["moved", "deleted"])
def test_recent_actions_do_not_name_an_account_that_left_the_facility(
    client,
    admin_user,
    facility,
    second_facility,
    rls_test_role,  # noqa: F811
    change,
):
    colleague = User.objects.create_user(
        username="former-colleague", display_name=COLLEAGUE, role=User.Role.STAFF, facility=facility
    )
    _record(admin_user, colleague)
    client.force_login(admin_user)
    with as_rls_role(rls_test_role):
        assert COLLEAGUE in client.get(PAGES[0]).content.decode()
    if change == "moved":
        colleague.facility = second_facility
        colleague.save()
    else:
        colleague.delete()
    with as_rls_role(rls_test_role):
        assert COLLEAGUE not in client.get(PAGES[0]).content.decode()


def test_an_object_of_another_kind_with_the_number_of_a_hidden_account_stays(client, accounts, admin_user, facility):
    """Entries store the primary key as text; only those on accounts are compared."""
    promoted, _colleague = accounts
    LogEntry.objects.create(
        user=admin_user,
        content_type=ContentType.objects.get_for_model(type(facility)),
        object_id=str(promoted.pk),
        object_repr="Synthetic other object",
        action_flag=CHANGE,
        change_message="[]",
    )
    client.force_login(admin_user)
    assert "Synthetic other object" in client.get(PAGES[0]).content.decode()


def test_the_login_page_of_the_administration_opens_without_an_account(client):
    assert client.get("/admin-mgmt/login/").status_code == 200


def test_the_list_needs_no_query_per_entry(client, admin_user, facility):
    """A rule applied row by row would ask for each account."""
    client.force_login(admin_user)
    counts = []
    for number in range(2):
        for index in range(1 if number == 0 else 6):
            account = User.objects.create_user(
                username=f"colleague-{number}-{index}", role=User.Role.STAFF, facility=facility
            )
            _record(admin_user, account)
        client.get(PAGES[0])
        with CaptureQueriesContext(connection) as queries:
            client.get(PAGES[0])
        counts.append(len(queries))
    assert counts[0] == counts[1]
