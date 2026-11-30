"""Refs #2983, decision 6: the online person list and the offline list share one order.

Online the list sorts by ``pseudonym`` with the database default collation. On the
shipped image (Alpine/musl PostgreSQL, ``en_US.utf8``) that compares code points, so
the expected order lives in ``data/person_list_order.json`` and the offline list
(``tests/js/offline-client-list-order.test.mjs``) is pinned to the same file. A
database whose collation sorts by language (glibc, ICU) fails here on purpose:
the device cannot know that rule.
"""

import json
import random
from pathlib import Path

import pytest

from core.models import Client

pytestmark = pytest.mark.django_db

DATA = Path(__file__).parent / "data" / "person_list_order.json"


def expected_order():
    """Read the shared order when a test runs, not at import time (Refs #1600)."""
    return json.loads(DATA.read_text(encoding="utf-8"))["ascending"]


@pytest.mark.parametrize(
    ("sort", "descending"), [("", False), ("own:base:pseudonym", False), ("-own:base:pseudonym", True)]
)
def test_online_person_list_uses_the_shared_order(client, facility, staff_user, sort, descending):
    expected = expected_order()
    names = list(expected)
    random.Random(2983).shuffle(names)
    for name in names:
        Client.objects.create(facility=facility, pseudonym=name)
    client.force_login(staff_user)
    response = client.get("/clients/", {"sort": sort} if sort else {})
    assert response.status_code == 200
    assert [row.pseudonym for row in response.context["clients"]] == (expected[::-1] if descending else expected)
