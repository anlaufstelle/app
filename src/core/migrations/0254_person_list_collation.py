# Refs #2983 (decision 6): German order for the person list, online as on the device.
#
# ICU collation with German rules and numbers compared by value ("Stern-2" before
# "Stern-10"); the device uses Intl.Collator("de", {numeric: true}). A PostgreSQL
# built without ICU stops here with "ICU is not supported in this build" instead
# of failing later on the person list. The shipped images (postgres:*-alpine and
# deploy/postgres/Dockerfile) are built with ICU.
#
# IF NOT EXISTS, like TrigramExtension in 0055 and CREATE OR REPLACE FUNCTION in
# the RLS migrations: a collation is no table. Restoring a dump from before this
# migration with pg_restore --clean --if-exists into a database that already ran
# it keeps the collation but not the migration record, and the next migrate runs
# this migration again.

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("core", "0253_feature_time_budget")]

    operations = [
        migrations.RunSQL(
            sql="CREATE COLLATION IF NOT EXISTS \"de_natural\" (provider = icu, locale = 'de-u-kn')",
            reverse_sql='DROP COLLATION IF EXISTS "de_natural"',
        ),
    ]
