import pytest
from django.db import connection
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.executor import MigrationExecutor


@pytest.mark.django_db(transaction=True)
def test_article_type_migration_refuses_rollback_with_multiple_types(facility):
    old = [("core", "0212_merge_knowledge_and_personal_notes")]
    new = [("core", "0213_knowledge_article_types")]
    leaves = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        old_state = MigrationExecutor(connection).migrate(old)
        old_state.apps.get_model("core", "DocumentType").objects.create(
            facility_id=facility.pk, name="Wissensartikel", slug="wissensartikel", entity_type="knowledge"
        )
        new_state = MigrationExecutor(connection).migrate(new)
        document_type = new_state.apps.get_model("core", "DocumentType")
        second = document_type.objects.create(
            facility_id=facility.pk, name="Checkliste", slug="checkliste", entity_type="knowledge"
        )
        with pytest.raises(IrreversibleError, match="multiple article types"):
            MigrationExecutor(connection).migrate(old)
        assert document_type.objects.filter(facility_id=facility.pk, entity_type="knowledge").count() == 2
        second.delete()
        MigrationExecutor(connection).migrate(old)
    finally:
        MigrationExecutor(connection).migrate(leaves)
