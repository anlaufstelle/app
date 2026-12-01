import django.core.validators
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0250_report_display_settings")]

    operations = [
        migrations.AddField(
            model_name="case",
            name="time_budget_minutes",
            field=models.PositiveIntegerField(
                blank=True,
                null=True,
                validators=[django.core.validators.MinValueValidator(1)],
                verbose_name="Zeitbudget in Minuten",
            ),
        ),
    ]
