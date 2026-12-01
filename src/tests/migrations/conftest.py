import pytest
from django.db import connection

from core.constants import PERSON_LIST_COLLATION


@pytest.fixture(autouse=True)
def _drop_the_person_list_collation(django_db_blocker):
    """Let the migrator replay 0254 (Refs #2983).

    ``MigratorTestCase`` starts each test by dropping every model table and the
    migration records, then migrates forward and back to the leaf. A collation
    is no table, so it survived and ``CreateCollation`` in 0254 failed with
    "already exists" on the way back to the leaf. Dropping it first gives the
    replay the clean start the migrator assumes; 0254 creates it again.
    """
    with django_db_blocker.unblock(), connection.cursor() as cursor:
        cursor.execute(f'DROP COLLATION IF EXISTS "{PERSON_LIST_COLLATION}"')
