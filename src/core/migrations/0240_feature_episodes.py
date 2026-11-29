from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0239_feature_cases")]

    operations = [
        migrations.AddField(
            model_name="settings",
            name="feature_episodes",
            field=models.BooleanField(db_default=True, default=True, verbose_name="Episoden"),
        ),
    ]
