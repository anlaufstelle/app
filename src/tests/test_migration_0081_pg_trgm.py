"""A fresh database assigns extension ownership to 0055 alone."""

from uuid import uuid4

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor


@pytest.mark.django_db(transaction=True)
def test_trigram_extension_survives_0081_reverse(monkeypatch):
    name = f"test_trgm_{uuid4().hex}"
    with connection._nodb_cursor() as cursor:
        cursor.execute(f'CREATE DATABASE "{name}" TEMPLATE template0')
    connection.close()
    try:
        with monkeypatch.context() as patch:
            patch.setitem(connection.settings_dict, "NAME", name)
            for target, present in (
                ("0081_add_event_search_text", True),
                ("0080_case_client_required", True),
                ("0054_workitem_recurrence", False),
            ):
                MigrationExecutor(connection).migrate([("core", target)])
                with connection.cursor() as cursor:
                    cursor.execute(
                        "SELECT EXISTS(SELECT FROM pg_extension WHERE extname='pg_trgm'), "
                        "to_regclass('client_pseudonym_trgm_idx') IS NOT NULL"
                    )
                    assert cursor.fetchone() == (present, present)
    finally:
        connection.close()
        with connection._nodb_cursor() as cursor:
            cursor.execute(f'DROP DATABASE "{name}"')
