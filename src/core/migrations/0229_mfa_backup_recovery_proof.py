from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0228_retention_urgency_thresholds")]

    operations = [
        migrations.AddField(
            model_name="user",
            name="mfa_backup_recovery_digest",
            field=models.CharField(blank=True, default="", editable=False, max_length=64),
        ),
        migrations.AddField(
            model_name="user",
            name="mfa_backup_recovery_expires_at",
            field=models.DateTimeField(editable=False, null=True),
        ),
    ]
