"""The carrier default columns are schema only and reversible (Refs #2998)."""

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from core.models import DocumentType, Settings

NEW_COLUMNS = {
    "default_client_document_type_id",
    "default_case_document_type_id",
    "default_episode_document_type_id",
    "default_workitem_document_type_id",
}


def _settings_columns():
    with connection.cursor() as cursor:
        cursor.execute("SELECT column_name FROM information_schema.columns WHERE table_name = 'core_settings'")
        return {row[0] for row in cursor.fetchall()}


@pytest.mark.django_db(transaction=True)
def test_migration_round_trip_keeps_existing_settings(facility):
    contact_type = DocumentType.objects.create(facility=facility, name="Kontakt", entity_type="event")
    Settings.objects.create(facility=facility, default_document_type=contact_type, retention_personal_notes_days=45)
    leaves = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        MigrationExecutor(connection).migrate([("core", "0212_merge_knowledge_and_personal_notes")])
        assert not NEW_COLUMNS & _settings_columns()

        state = MigrationExecutor(connection).migrate([("core", "0213_settings_default_document_types")])
        assert _settings_columns() >= NEW_COLUMNS
        migrated = state.apps.get_model("core", "Settings").objects.get(pk=facility.pk)
        assert migrated.default_document_type_id == contact_type.pk
        assert migrated.retention_personal_notes_days == 45
        for column in NEW_COLUMNS:
            assert getattr(migrated, column) is None
    finally:
        MigrationExecutor(connection).migrate(leaves)
