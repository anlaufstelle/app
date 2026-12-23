"""How often and at what cost the deletion of accounts asks what refers to them (Refs #3356).

The page asks once. A confirmed deletion asks once before its locks and once
behind its chain locks, where the answer decides: every further question
there prolongs the time in which the chains of the facilities are held.
"""

import pytest
from django.db import connection
from django.test import Client as HttpClient
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from core.admin.account_references import accounts_named_out_of_sight
from core.admin.users import UserAdmin
from core.models import Client, User
from core.services.audit import chain
from tests._field_deletion_helpers import delete_action
from tests.test_rls_functional import as_rls_role, rls_test_role  # noqa: F401

pytestmark = [pytest.mark.postgres, pytest.mark.django_db]


@pytest.fixture
def accounts(facility):
    return [User.objects.create_user(username=f"account-{number}", facility=facility) for number in range(3)]


@pytest.fixture
def signed_in(admin_user):
    http = HttpClient()
    http.force_login(admin_user)
    return http


@pytest.fixture
def questions(monkeypatch):
    """Record for every question which accounts it is about and whether the chain locks are held."""
    asked = []
    held = []
    ask, lock = UserAdmin.undeletable_reasons, chain.lock_chains

    def recording_ask(self, request, pks):
        asked.append(("behind the locks" if held else "before the locks", set(pks)))
        return ask(self, request, pks)

    def recording_lock(*args, **kwargs):
        order = lock(*args, **kwargs)
        held.append(True)
        return order

    monkeypatch.setattr(UserAdmin, "undeletable_reasons", recording_ask)
    monkeypatch.setattr(chain, "lock_chains", recording_lock)
    return asked


def test_a_single_deletion_asks_once_on_each_side_of_the_locks(signed_in, accounts, questions):
    pk = accounts[0].pk
    path = reverse("admin:core_user_delete", args=[pk])

    assert signed_in.get(path).status_code == 200
    assert questions == [("before the locks", {pk})]
    questions.clear()

    assert signed_in.post(path, {"post": "yes"}).status_code == 302
    assert questions == [("before the locks", {pk}), ("behind the locks", {pk})]
    assert not User.objects.filter(pk=pk).exists()


def test_a_bulk_deletion_asks_once_on_each_side_of_the_locks(signed_in, accounts, questions):
    pks = {account.pk for account in accounts}

    page = delete_action(signed_in, pks)
    assert page.status_code == 200
    assert questions == [("before the locks", pks)]
    questions.clear()

    assert delete_action(signed_in, pks, confirm=page).status_code == 302
    assert questions == [("before the locks", pks), ("behind the locks", pks)]
    assert not User.objects.filter(pk__in=pks).exists()


def test_hidden_rows_are_told_from_visible_ones_by_account(
    facility,
    second_facility,
    accounts,
    rls_test_role,  # noqa: F811
):
    only_visible, both, only_hidden = accounts
    for number, (place, account) in enumerate(
        [(facility, only_visible), (facility, both), (second_facility, both), (second_facility, only_hidden)]
    ):
        Client.objects.create(facility=place, pseudonym=f"Person {number}", created_by=account)
    pks = [account.pk for account in accounts]

    with as_rls_role(rls_test_role, facility.pk):
        assert accounts_named_out_of_sight(pks) == {both.pk, only_hidden.pk}
        assert accounts_named_out_of_sight([only_visible.pk]) == set()


def test_the_count_does_not_visit_the_tables_for_each_account(accounts):
    """A subquery for each account and field was dear enough for PostgreSQL to compile it, for seconds."""
    with CaptureQueriesContext(connection) as queries:
        accounts_named_out_of_sight([account.pk for account in accounts])

    counts = [query["sql"] for query in queries if "COUNT(" in query["sql"]]
    assert len(counts) == 2
    for sql in counts:
        assert sql.count("COUNT(") == sql.count(" UNION ALL ") + 1 > 40
        assert '"core_user"."id")' not in sql
