from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0230_fieldtemplate_link_type")]

    operations = [
        migrations.AddField(
            model_name="eventhistory",
            name="idempotency_key",
            field=models.CharField(editable=False, max_length=64, null=True),
        ),
        migrations.AddField(
            model_name="eventhistory",
            name="idempotency_payload_hash",
            field=models.CharField(editable=False, max_length=64, null=True),
        ),
        migrations.AddConstraint(
            model_name="eventhistory",
            constraint=models.UniqueConstraint(
                condition=models.Q(idempotency_key__isnull=False),
                fields=("event", "changed_by", "idempotency_key"),
                name="eventhistory_unique_edit_key",
            ),
        ),
    ]
