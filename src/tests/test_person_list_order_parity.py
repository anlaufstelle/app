"""Refs #2983, decision 6: the online person list and the offline list share one order.

Online the person list compares names with the ICU collation ``de_natural``
(German rules, numbers by value; created by migration 0254). The device compares
with ``Intl.Collator("de", {numeric: true})`` and falls back to code points where
the collator sees two names as equal, as PostgreSQL's deterministic collation does.
The expected order lives in ``data/person_list_order.json``; the offline list
(``tests/js/offline-client-list-order.test.mjs``) is pinned to the same file.
"""

import json
import random
from pathlib import Path

import pytest
from django.db import connection
from django.urls import reverse

from core.constants import PERSON_LIST_COLLATION
from core.models import Client

pytestmark = pytest.mark.django_db

DATA = Path(__file__).parent / "data" / "person_list_order.json"


def expected_order():
    """Read the shared order when a test runs, not at import time (Refs #1600)."""
    return json.loads(DATA.read_text(encoding="utf-8"))["ascending"]


def create_shuffled(facility, names):
    shuffled = list(names)
    random.Random(2983).shuffle(shuffled)
    for name in shuffled:
        Client.objects.create(facility=facility, pseudonym=name)


@pytest.mark.parametrize(
    ("sort", "descending"), [("", False), ("own:base:pseudonym", False), ("-own:base:pseudonym", True)]
)
def test_online_person_list_uses_the_shared_order(client, facility, staff_user, sort, descending):
    expected = expected_order()
    create_shuffled(facility, expected)
    client.force_login(staff_user)
    listed = []
    for page in (1, 2):
        response = client.get("/clients/", {"sort": sort, "page": page} if sort else {"page": page})
        assert response.status_code == 200
        listed.append([row.pseudonym for row in response.context["clients"]])
    # The order carries across the page boundary: every name exactly once, none skipped.
    assert len(listed[0]) < len(expected)
    assert listed[0] + listed[1] == (expected[::-1] if descending else expected)


def test_person_autocomplete_without_contacts_uses_the_shared_order(client, facility, staff_user):
    """People without a contact share the same recency, so the name order decides which 30 are offered."""
    expected = expected_order()
    assert len(expected) > 30
    create_shuffled(facility, expected)
    client.force_login(staff_user)
    response = client.get(reverse("core:client_autocomplete"))
    assert response.status_code == 200
    assert [row["pseudonym"] for row in response.json()] == expected[:30]


def test_the_person_list_collation_is_german_with_numbers_by_value():
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT collprovider, colllocale, collisdeterministic FROM pg_collation WHERE collname = %s",
            [PERSON_LIST_COLLATION],
        )
        assert cursor.fetchall() == [("i", "de-u-kn", True)]


def test_person_search_hits_use_the_shared_order(client, facility, staff_user):
    expected = [name for name in expected_order() if "er" in name.lower()]
    assert len(expected) >= 6
    create_shuffled(facility, expected_order())
    client.force_login(staff_user)
    response = client.get(reverse("core:search"), {"q": "er", "type": "person"})
    assert response.status_code == 200
    assert [row.pseudonym for row in response.context["clients"]] == expected
