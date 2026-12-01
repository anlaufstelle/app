from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0252_settings_default_knowledge_document_type")]

    operations = [
        migrations.AddField(
            model_name="settings",
            name="feature_time_budget",
            field=models.BooleanField(db_default=False, default=False, verbose_name="Zeitbudget"),
        ),
    ]
