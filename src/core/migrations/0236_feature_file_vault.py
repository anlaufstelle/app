from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0235_feature_handover")]

    operations = [
        migrations.AddField(
            model_name="settings",
            name="feature_file_vault",
            field=models.BooleanField(db_default=True, default=True, verbose_name="Dateien"),
        ),
    ]
