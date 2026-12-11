from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0260_audit_chain_break_acknowledgement"),
    ]

    operations = [
        migrations.AddField(
            model_name="settings",
            name="shoulder_surfing_protection_enabled",
            field=models.BooleanField(
                db_default=True,
                default=True,
                verbose_name="Mitschauen-Schutz aktivieren",
            ),
        ),
    ]
