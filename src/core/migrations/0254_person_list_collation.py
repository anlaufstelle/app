# Refs #2983 (decision 6): German order for the person list, online as on the device.
#
# ICU collation with German rules and numbers compared by value ("Stern-2" before
# "Stern-10"); the device uses Intl.Collator("de", {numeric: true}). A PostgreSQL
# built without ICU stops here with "ICU is not supported in this build" instead
# of failing later on the person list. The shipped images (postgres:*-alpine and
# deploy/postgres/Dockerfile) are built with ICU.

from django.contrib.postgres.operations import CreateCollation
from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("core", "0253_feature_time_budget")]

    operations = [
        CreateCollation("de_natural", locale="de-u-kn", provider="icu"),
    ]
