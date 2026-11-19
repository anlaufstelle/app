"""The additive view metadata leaves old encrypted filter definitions intact."""

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from core.services.saved_list_filters import make_definition, mutate_saved_filter


@pytest.mark.django_db(transaction=True)
def test_named_view_migration_preserves_existing_encrypted_filters(facility, staff_user):
    saved = mutate_saved_filter(
        facility,
        staff_user,
        "clients",
        "create",
        name="Alt",
        definition=make_definition("clients", {"stage": "identified"}, facility, staff_user),
    )
    ciphertext = saved.definition_encrypted
    leaves = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        MigrationExecutor(connection).migrate([("core", "0204_list_columns")])
        state = MigrationExecutor(connection).migrate([("core", "0205_named_list_views")])
        historical_filter = state.apps.get_model("core", "SavedListFilter")
        migrated = historical_filter.objects.get(pk=saved.pk)
        assert migrated.is_view is False
        assert migrated.definition_encrypted == ciphertext
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT character_maximum_length FROM information_schema.columns "
                "WHERE table_name = 'core_savedlistfilter' AND column_name = 'list_kind'"
            )
            assert cursor.fetchone() == (20,)
    finally:
        MigrationExecutor(connection).migrate(leaves)
