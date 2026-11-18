"""Privater Notizblock je Konto und Einrichtung, mit RLS (Refs #2935).

Diese Migration lebt vorerst nur auf den ``deploy/crm-*``-Zweigen. Bringt
Upstream eine eigene Migration hinter ``0205_named_list_views``, hat der
Graph zwei Enden: dann vor dem Deploy ``manage.py makemigrations --merge``
ausfuehren und die Merge-Migration mit ausliefern (Maintainer-Entscheid
18.11.2026). Diese Datei dabei weder umbenennen noch umnummerieren — auf der
Instanz ist sie unter diesem Namen als angewendet verbucht.
"""

import uuid

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0205_named_list_views"),
    ]

    operations = [
        migrations.CreateModel(
            name="PersonalNote",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("body", models.JSONField()),
                ("revision", models.PositiveIntegerField(default=1)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "facility",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="personal_notes",
                        to="core.facility",
                    ),
                ),
                (
                    "owner",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="personal_notes",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "constraints": [
                    models.UniqueConstraint(fields=("facility", "owner"), name="unique_personal_note_owner")
                ],
            },
        ),
        migrations.RunSQL(
            sql="""
                ALTER TABLE core_personalnote ENABLE ROW LEVEL SECURITY;
                ALTER TABLE core_personalnote FORCE ROW LEVEL SECURITY;
                CREATE POLICY facility_isolation ON core_personalnote USING (
                    facility_id::text = current_setting('app.current_facility_id', true)
                    OR current_setting('app.is_super_admin', true) = 'true'
                );
            """,
            reverse_sql="""
                DROP POLICY IF EXISTS facility_isolation ON core_personalnote;
                ALTER TABLE core_personalnote DISABLE ROW LEVEL SECURITY;
            """,
        ),
    ]
