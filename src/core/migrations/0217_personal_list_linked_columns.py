from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0216_saved_editorial_filter_pins")]

    operations = [
        migrations.AddField(
            model_name="personallistcolumns",
            name="linked_columns",
            field=models.JSONField(blank=True, null=True),
        ),
    ]
