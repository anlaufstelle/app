from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0241_feature_goals")]

    operations = [
        migrations.AddField(
            model_name="settings",
            name="feature_clients",
            field=models.BooleanField(db_default=True, default=True, verbose_name="Personen"),
        ),
    ]
