from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0206_default_list_views")]

    operations = [
        migrations.AlterField(
            model_name="documenttype",
            name="entity_type",
            field=models.CharField(
                choices=[
                    ("event", "Ereignis"),
                    ("client", "Person"),
                    ("case", "Fall"),
                    ("episode", "Episode"),
                    ("workitem", "Aufgabe"),
                    ("knowledge", "Wissensartikel"),
                ],
                default="event",
                help_text="Auf welche Entität sich Dokumente dieses Typs beziehen. Nach Erstellung unveränderbar.",
                max_length=20,
                verbose_name="Entitätstyp",
            ),
        ),
        migrations.AddConstraint(
            model_name="documenttype",
            constraint=models.UniqueConstraint(
                fields=["facility"],
                condition=models.Q(entity_type="knowledge"),
                name="unique_facility_knowledge_type",
            ),
        ),
        migrations.AddConstraint(
            model_name="documenttype",
            constraint=models.CheckConstraint(
                condition=~models.Q(entity_type="knowledge")
                | models.Q(is_active=True, sensitivity="normal", system_type__isnull=True, tally_enabled=False),
                name="documenttype_knowledge_public_active",
            ),
        ),
    ]
