from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0256_goal_time_budgets")]

    operations = [
        migrations.AddField(
            model_name="documenttype",
            name="default_billable",
            field=models.BooleanField(
                db_default=False, default=False, verbose_name="Neue Kontakte als abrechenbar vorbelegen"
            ),
        ),
        migrations.AddField(
            model_name="event",
            name="is_billable",
            field=models.BooleanField(db_default=False, default=False, verbose_name="Abrechenbar"),
        ),
    ]
