"""Knowledgebase tables, facility isolation and revision ownership (Refs #94)."""

import uuid

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


def _enable_facility_rls(table):
    return f"""
        ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;
        ALTER TABLE {table} FORCE ROW LEVEL SECURITY;
        CREATE POLICY facility_isolation ON {table} USING (
            facility_id::text = current_setting('app.current_facility_id', true)
            OR current_setting('app.is_super_admin', true) = 'true'
        );
    """


def _disable_facility_rls(table):
    return f"""
        DROP POLICY facility_isolation ON {table};
        ALTER TABLE {table} DISABLE ROW LEVEL SECURITY;
    """


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0209_knowledge_document_type"),
    ]

    operations = [
        migrations.CreateModel(
            name="KnowledgeArticle",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("archived_at", models.DateTimeField(null=True)),
                (
                    "document_type",
                    models.ForeignKey(on_delete=django.db.models.deletion.RESTRICT, to="core.documenttype"),
                ),
                (
                    "facility",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="knowledge_articles",
                        to="core.facility",
                    ),
                ),
            ],
        ),
        migrations.CreateModel(
            name="KnowledgeArticleRevision",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("published_at", models.DateTimeField(null=True)),
                ("data_json", models.JSONField()),
                (
                    "article",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="revisions",
                        to="core.knowledgearticle",
                    ),
                ),
                (
                    "created_by",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "facility",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE, related_name="+", to="core.facility"
                    ),
                ),
            ],
        ),
        migrations.AddField(
            model_name="knowledgearticle",
            name="draft_revision",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="+",
                to="core.knowledgearticlerevision",
            ),
        ),
        migrations.AddField(
            model_name="knowledgearticle",
            name="published_revision",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="+",
                to="core.knowledgearticlerevision",
            ),
        ),
        migrations.AddConstraint(
            model_name="knowledgearticlerevision",
            constraint=models.UniqueConstraint(fields=("article", "id"), name="knowledge_revision_article_id_uq"),
        ),
        migrations.AddConstraint(
            model_name="knowledgearticle",
            constraint=models.UniqueConstraint(fields=("id", "facility"), name="knowledge_article_id_facility_uq"),
        ),
        migrations.AddConstraint(
            model_name="knowledgearticle",
            constraint=models.CheckConstraint(
                condition=models.Q(("draft_revision", models.F("published_revision")), _negated=True),
                name="knowledge_distinct_revisions",
            ),
        ),
        migrations.RunSQL(
            sql=_enable_facility_rls("core_knowledgearticle") + _enable_facility_rls("core_knowledgearticlerevision"),
            reverse_sql=(
                _disable_facility_rls("core_knowledgearticle") + _disable_facility_rls("core_knowledgearticlerevision")
            ),
        ),
        migrations.RunSQL(
            sql="""
            ALTER TABLE core_knowledgearticle
                ADD CONSTRAINT knowledge_document_type_facility
                FOREIGN KEY (document_type_id, facility_id) REFERENCES core_documenttype (id, facility_id)
                DEFERRABLE INITIALLY DEFERRED;
            ALTER TABLE core_knowledgearticlerevision
                ADD CONSTRAINT knowledge_revision_article_facility
                FOREIGN KEY (article_id, facility_id) REFERENCES core_knowledgearticle (id, facility_id)
                DEFERRABLE INITIALLY DEFERRED;
            ALTER TABLE core_knowledgearticle
                ADD CONSTRAINT knowledge_draft_revision_owner
                FOREIGN KEY (id, draft_revision_id) REFERENCES core_knowledgearticlerevision (article_id, id)
                DEFERRABLE INITIALLY DEFERRED,
                ADD CONSTRAINT knowledge_published_revision_owner
                FOREIGN KEY (id, published_revision_id) REFERENCES core_knowledgearticlerevision (article_id, id)
                DEFERRABLE INITIALLY DEFERRED;
            """,
            reverse_sql="""
            ALTER TABLE core_knowledgearticle
                DROP CONSTRAINT knowledge_draft_revision_owner,
                DROP CONSTRAINT knowledge_published_revision_owner,
                DROP CONSTRAINT knowledge_document_type_facility;
            ALTER TABLE core_knowledgearticlerevision DROP CONSTRAINT knowledge_revision_article_facility;
            """,
        ),
    ]
