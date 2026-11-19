from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0205_named_list_views")]

    operations = [
        migrations.AddField(
            model_name="savedlistfilter", name="is_default", field=models.BooleanField(default=False, db_default=False)
        ),
        migrations.AddConstraint(
            model_name="savedlistfilter",
            constraint=models.UniqueConstraint(
                fields=("facility", "owner", "list_kind"),
                condition=models.Q(is_default=True),
                name="saved_filter_one_default",
            ),
        ),
        migrations.AddConstraint(
            model_name="savedlistfilter",
            constraint=models.CheckConstraint(
                condition=models.Q(is_default=False) | models.Q(is_view=True),
                name="saved_default_is_view",
            ),
        ),
    ]
