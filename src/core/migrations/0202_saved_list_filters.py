"""Personal encrypted list definitions with facility RLS (Refs #2911)."""

import uuid

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0201_field_visibility_switches"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="SavedListFilter",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                (
                    "list_kind",
                    models.CharField(
                        choices=[("events", "Kontakte"), ("clients", "Personen"), ("cases", "Fälle")], max_length=10
                    ),
                ),
                ("name_encrypted", models.JSONField()),
                ("definition_encrypted", models.JSONField()),
                ("revision", models.PositiveIntegerField(default=1)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "facility",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="saved_list_filters",
                        to="core.facility",
                    ),
                ),
                (
                    "owner",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="saved_list_filters",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "ordering": ["created_at", "pk"],
                "indexes": [models.Index(fields=["facility", "owner", "list_kind"], name="saved_filter_owner_list")],
            },
        ),
        migrations.RunSQL(
            sql="""
                ALTER TABLE core_savedlistfilter ENABLE ROW LEVEL SECURITY;
                ALTER TABLE core_savedlistfilter FORCE ROW LEVEL SECURITY;
                CREATE POLICY facility_isolation ON core_savedlistfilter USING (
                    facility_id::text = current_setting('app.current_facility_id', true)
                    OR current_setting('app.is_super_admin', true) = 'true'
                );
            """,
            reverse_sql="""
                DROP POLICY IF EXISTS facility_isolation ON core_savedlistfilter;
                ALTER TABLE core_savedlistfilter DISABLE ROW LEVEL SECURITY;
            """,
        ),
    ]
