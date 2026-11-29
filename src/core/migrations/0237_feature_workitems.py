from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0236_feature_file_vault")]

    operations = [
        migrations.AddField(
            model_name="settings",
            name="feature_workitems",
            field=models.BooleanField(db_default=True, default=True, verbose_name="Aufgaben"),
        ),
    ]
