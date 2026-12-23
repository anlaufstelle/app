"""An error while the end of the system chain is read surfaces as itself, and the elevation ends with it (Refs #3360).

Every entry of the system chain reads the end of that chain with
``app.is_super_admin`` raised, inside the transaction of the entry. The setting
was reset in a ``finally``. After a database error the transaction accepts no
statement, so the reset raised "current transaction is aborted" and replaced
the cause: a cancelled statement or a lock timeout was logged as something else.
"""

import pytest
from django.db import DataError, OperationalError, connection, transaction

from core.models import AuditLog
from core.services.audit import audit_event
from core.services.audit.chain import _system_chain_latest_link_raw, verify_chain

pytestmark = [pytest.mark.postgres, pytest.mark.django_db(transaction=True)]

OWN_SETTING = "false"


def _setting():
    with connection.cursor() as cursor:
        cursor.execute("SELECT current_setting('app.is_super_admin', true)")
        return cursor.fetchone()[0]


def _database_error(execute, many, context):
    return execute("SELECT 1 / 0", None, many, context)


def _database_error_before_the_statement_is_sent(execute, many, context):
    raise OperationalError("not sent")


def _other_error(execute, many, context):
    raise ValueError("no database error")


errors = pytest.mark.parametrize(
    ("fail", "error"),
    [
        (_database_error, DataError),
        (_database_error_before_the_statement_is_sent, OperationalError),
        (_other_error, ValueError),
    ],
    ids=["database error", "database error before the statement is sent", "other error"],
)


@pytest.fixture
def failing_read():
    """Let the read of the chain end fail; the setting it runs under is recorded."""
    settings = []

    def install(fail):
        def observe(execute, sql, params, many, context):
            if sql.startswith('SELECT "timestamp", "entry_hash" FROM "core_auditlog"'):
                settings.append(_setting())
                return fail(execute, many, context)
            return execute(sql, params, many, context)

        return connection.execute_wrapper(observe)

    install.settings = settings
    return install


@errors
def test_the_error_surfaces_and_the_callers_transaction_keeps_its_own_setting(failing_read, fail, error):
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SELECT set_config('app.is_super_admin', %s, true)", [OWN_SETTING])
        with pytest.raises(error), failing_read(fail):
            _system_chain_latest_link_raw()
        assert failing_read.settings == ["true"]
        assert _setting() == OWN_SETTING
        # The window is closed again: the next entry may read.
        _system_chain_latest_link_raw()
        assert _setting() == OWN_SETTING


@errors
def test_an_entry_that_fails_there_leaves_no_elevation_behind(super_admin_user, failing_read, fail, error):
    with pytest.raises(error), failing_read(fail):
        audit_event(AuditLog.Action.SYSTEM_VIEW, user=super_admin_user, facility=None)
    assert failing_read.settings == ["true"]
    assert (_setting() or "") == ""

    audit_event(AuditLog.Action.SYSTEM_VIEW, user=super_admin_user, facility=None)
    assert (_setting() or "") == ""
    chain = verify_chain(None)
    assert chain.ok, chain.breaks
    assert chain.rows_checked == 1
