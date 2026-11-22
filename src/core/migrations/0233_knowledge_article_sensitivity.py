from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0232_contact_stage_labels")]

    operations = [
        migrations.RemoveConstraint(model_name="documenttype", name="documenttype_knowledge_public_active"),
        migrations.AddConstraint(
            model_name="documenttype",
            constraint=models.CheckConstraint(
                condition=~models.Q(entity_type="knowledge")
                | models.Q(is_active=True, system_type__isnull=True, tally_enabled=False),
                name="documenttype_knowledge_public_active",
            ),
        ),
    ]
