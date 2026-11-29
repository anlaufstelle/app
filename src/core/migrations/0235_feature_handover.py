from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0233_knowledge_article_sensitivity")]

    operations = [
        migrations.AddField(
            model_name="settings",
            name="feature_handover",
            field=models.BooleanField(db_default=True, default=True, verbose_name="Übergabe"),
        ),
    ]
