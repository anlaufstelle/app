from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0240_feature_episodes")]

    operations = [
        migrations.AddField(
            model_name="settings",
            name="feature_goals",
            field=models.BooleanField(db_default=True, default=True, verbose_name="Wirkungsziele"),
        ),
    ]
