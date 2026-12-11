"""Existing facilities keep the shoulder-surfing protection after the migration (Refs #3098)."""

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

BEFORE = ("core", "0260_audit_chain_break_acknowledgement")
AFTER = ("core", "0261_settings_shoulder_surfing_protection")
COLUMN = (
    "SELECT 1 FROM information_schema.columns "
    "WHERE table_name = 'core_settings' AND column_name = 'shoulder_surfing_protection_enabled'"
)


@pytest.mark.django_db(transaction=True)
def test_existing_settings_stay_protected_and_the_migration_reverses(settings_obj):
    leaves = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        MigrationExecutor(connection).migrate([BEFORE])
        with connection.cursor() as cursor:
            cursor.execute(COLUMN)
            assert cursor.fetchone() is None

        state = MigrationExecutor(connection).migrate([AFTER])
        migrated = state.apps.get_model("core", "Settings").objects.get(pk=settings_obj.pk)
        assert migrated.shoulder_surfing_protection_enabled is True
    finally:
        MigrationExecutor(connection).migrate(leaves)
