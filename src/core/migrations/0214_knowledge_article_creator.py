import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models
from django.db.models import OuterRef, Subquery

from core.utils.migration_guards import assert_migration_role_bypasses_rls


def backfill_article_creators(apps, schema_editor):
    assert_migration_role_bypasses_rls(schema_editor)
    article_model = apps.get_model("core", "KnowledgeArticle")
    revision_model = apps.get_model("core", "KnowledgeArticleRevision")
    database = schema_editor.connection.alias
    first_revision = (
        revision_model.objects.using(database)
        .filter(article_id=OuterRef("pk"), facility_id=OuterRef("facility_id"))
        .order_by("created_at", "pk")
    )
    article_model.objects.using(database).filter(created_by__isnull=True).update(
        created_by_id=Subquery(first_revision.values("created_by_id")[:1])
    )


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0213_knowledge_article_types"),
    ]

    operations = [
        migrations.AddField(
            model_name="knowledgearticle",
            name="created_by",
            field=models.ForeignKey(
                null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="+", to=settings.AUTH_USER_MODEL
            ),
        ),
        migrations.RunPython(backfill_article_creators, migrations.RunPython.noop),
    ]
