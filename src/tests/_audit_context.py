"""See the database context an audit entry is written in (Refs #3330).

``log_audit_event`` puts the context it found back after the entry is written,
so a test cannot read the one of the entry afterwards.
"""

from contextlib import contextmanager

from django.db import connection


@contextmanager
def audit_insert_contexts():
    """Collect ``(facility id, system flag)`` as set at each insert of an audit entry."""
    contexts = []

    def note(execute, sql, params, many, context):
        if sql.startswith('INSERT INTO "core_auditlog"'):
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT current_setting('app.current_facility_id', true), "
                    "       current_setting('app.is_super_admin', true)"
                )
                contexts.append(cursor.fetchone())
        return execute(sql, params, many, context)

    with connection.execute_wrapper(note):
        yield contexts
