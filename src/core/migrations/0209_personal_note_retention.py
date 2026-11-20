import django.core.validators
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0206_personal_note"),
        ("core", "0208_merge_fieldgroup_and_fieldtemplate"),
    ]

    operations = [
        migrations.AddField(
            model_name="settings",
            name="retention_personal_notes_days",
            field=models.PositiveIntegerField(
                default=90,
                help_text="Nach wie vielen Tagen ohne Änderung private Notizen endgültig gelöscht werden.",
                validators=[django.core.validators.MinValueValidator(1)],
                verbose_name="Aufbewahrung privater Notizen (Tage)",
            ),
        ),
    ]
