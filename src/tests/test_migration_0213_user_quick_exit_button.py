"""Existing accounts keep the quick exit button after the migration (Refs #2971)."""

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor


@pytest.mark.django_db(transaction=True)
def test_existing_users_keep_the_button_visible(staff_user):
    leaves = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        MigrationExecutor(connection).migrate([("core", "0212_merge_knowledge_and_personal_notes")])
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT 1 FROM information_schema.columns "
                "WHERE table_name = 'core_user' AND column_name = 'show_quick_exit_button'"
            )
            assert cursor.fetchone() is None

        state = MigrationExecutor(connection).migrate([("core", "0213_user_quick_exit_button")])
        migrated = state.apps.get_model("core", "User").objects.get(pk=staff_user.pk)
        assert migrated.show_quick_exit_button is True
    finally:
        MigrationExecutor(connection).migrate(leaves)
