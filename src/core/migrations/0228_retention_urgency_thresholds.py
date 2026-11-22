from django.core.validators import MinValueValidator
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0227_event_list_label")]

    operations = [
        migrations.AddField(
            model_name="settings",
            name="retention_urgency_red_days",
            field=models.IntegerField(
                default=7,
                help_text="Vorschläge mit höchstens dieser Restfrist erscheinen in der Löschfristen-Übersicht rot.",
                validators=[MinValueValidator(1)],
                verbose_name="Rote Warnschwelle (Tage)",
            ),
        ),
        migrations.AddField(
            model_name="settings",
            name="retention_urgency_yellow_days",
            field=models.IntegerField(
                default=30,
                help_text=(
                    "Vorschläge innerhalb dieser Restfrist erscheinen gelb, bis sie die rote Warnschwelle erreichen."
                ),
                validators=[MinValueValidator(1)],
                verbose_name="Gelbe Warnschwelle (Tage)",
            ),
        ),
        migrations.AddConstraint(
            model_name="settings",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    retention_urgency_red_days__gte=1,
                    retention_urgency_red_days__lt=models.F("retention_urgency_yellow_days"),
                ),
                name="settings_retention_urgency_order",
            ),
        ),
    ]
