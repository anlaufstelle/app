"""An error inside ``rls_bypass_for_read`` surfaces as itself, and the elevation ends with it (Refs #3360).

The context manager reset the setting in a ``finally``. After a database error
the transaction accepts no statement, so the reset raised "current transaction
is aborted" and replaced the cause: a lock timeout or a cancelled statement in
a sign-in step was logged as something else.
"""

import pytest
from django.db import DataError, connection, transaction

from core.services.system import rls_bypass_for_read

pytestmark = [pytest.mark.postgres, pytest.mark.django_db(transaction=True)]

FACILITY_VIEW = "false"


def _setting():
    with connection.cursor() as cursor:
        cursor.execute("SELECT current_setting('app.is_super_admin', true)")
        return cursor.fetchone()[0]


def _divide_by_zero():
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1 / 0")


def _raise_value_error():
    raise ValueError("no database error")


@pytest.fixture
def outer_transaction():
    """A transaction of the caller with a setting of its own."""
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SELECT set_config('app.is_super_admin', %s, true)", [FACILITY_VIEW])
        yield


@pytest.mark.parametrize(("body", "error"), [(_divide_by_zero, DataError), (_raise_value_error, ValueError)])
def test_the_error_of_the_body_surfaces_and_the_elevation_ends(body, error):
    with pytest.raises(error), rls_bypass_for_read():
        assert _setting() == "true"
        body()
    assert (_setting() or "") == ""


@pytest.mark.parametrize(("body", "error"), [(_divide_by_zero, DataError), (_raise_value_error, ValueError)])
def test_the_callers_transaction_goes_on_with_its_own_setting(outer_transaction, body, error):
    with pytest.raises(error), rls_bypass_for_read():
        assert _setting() == "true"
        body()
    assert _setting() == FACILITY_VIEW


def test_without_an_error_the_callers_setting_returns(outer_transaction):
    with rls_bypass_for_read():
        assert _setting() == "true"
    assert _setting() == FACILITY_VIEW
