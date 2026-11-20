"""Join the knowledge and list branches without changing applied migrations."""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0208_merge_fieldgroup_and_fieldtemplate"),
        ("core", "0210_knowledge_articles"),
    ]

    operations = []
