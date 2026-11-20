from django.db import migrations
from django.db.migrations.exceptions import IrreversibleError
from django.db.models import Count

from core.utils.migration_guards import assert_migration_role_bypasses_rls


def guard_single_type_rollback(apps, schema_editor):
    assert_migration_role_bypasses_rls(schema_editor)
    document_type = apps.get_model("core", "DocumentType")
    multiple = (
        document_type.objects.using(schema_editor.connection.alias)
        .filter(entity_type="knowledge")
        .values("facility_id")
        .annotate(type_count=Count("pk"))
        .filter(type_count__gt=1)
    )
    if multiple.exists():
        raise IrreversibleError(
            "Cannot restore the single knowledge article type constraint while a facility has multiple article types. "
            "A database migration must reconcile the article types and their data before rolling back."
        )


class Migration(migrations.Migration):
    dependencies = [("core", "0212_merge_knowledge_and_personal_notes")]

    operations = [
        migrations.RemoveConstraint(model_name="documenttype", name="unique_facility_knowledge_type"),
        migrations.RunPython(migrations.RunPython.noop, guard_single_type_rollback),
    ]
