"""Order quick-exit values by committed changes, including bulk writes."""

from django.db import migrations, models

FORWARD = """
-- Browsers keep the revisions they received, also across a rollback of this
-- migration. A sequence created again therefore starts at the microseconds since
-- the epoch: above every value the dropped one issued, unless it counted more
-- than one change per microsecond since its own start. Below 2^53 until 2255, so
-- the browser still compares the numbers exactly.
DO $$
BEGIN
    EXECUTE 'CREATE SEQUENCE core_quick_exit_revision_seq START WITH '
        || floor(extract(epoch FROM clock_timestamp()) * 1000000)::bigint;
END;
$$;
-- Keep the sequence with its column when a schema reset drops the table.
ALTER SEQUENCE core_quick_exit_revision_seq OWNED BY core_facility.quick_exit_revision;

-- Trigger functions can survive the table reset and can be installed again.
CREATE OR REPLACE FUNCTION core_quick_exit_facility_revision() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        NEW.quick_exit_revision := nextval('core_quick_exit_revision_seq');
    ELSIF NEW.is_active IS DISTINCT FROM OLD.is_active
       OR NEW.quick_exit_revision > OLD.quick_exit_revision THEN
        NEW.quick_exit_revision := nextval('core_quick_exit_revision_seq');
    ELSE
        -- A stale model instance must never put an earlier revision back.
        NEW.quick_exit_revision := OLD.quick_exit_revision;
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER core_quick_exit_facility_revision
BEFORE INSERT OR UPDATE ON core_facility
FOR EACH ROW EXECUTE FUNCTION core_quick_exit_facility_revision();
UPDATE core_facility SET quick_exit_revision = quick_exit_revision + 1;

CREATE OR REPLACE FUNCTION core_quick_exit_bump_facility() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    -- This row lock serializes changes within a facility until commit. A reader
    -- joining the values and revision sees both before or both after the commit.
    IF TG_OP = 'UPDATE' AND NEW.facility_id IS DISTINCT FROM OLD.facility_id THEN
        -- A move touches two facilities. Lock them in one order for everybody:
        -- two rows moved in opposite directions would otherwise deadlock.
        PERFORM 1 FROM core_facility WHERE id IN (OLD.facility_id, NEW.facility_id)
        ORDER BY id FOR NO KEY UPDATE;
    END IF;
    IF TG_OP <> 'INSERT' THEN
        UPDATE core_facility SET quick_exit_revision = quick_exit_revision + 1
        WHERE id = OLD.facility_id;
    END IF;
    IF TG_OP = 'INSERT' THEN
        UPDATE core_facility SET quick_exit_revision = quick_exit_revision + 1
        WHERE id = NEW.facility_id;
    ELSIF TG_OP = 'UPDATE' AND NEW.facility_id IS DISTINCT FROM OLD.facility_id THEN
        UPDATE core_facility SET quick_exit_revision = quick_exit_revision + 1
        WHERE id = NEW.facility_id;
    END IF;
    RETURN NULL;
END;
$$;
CREATE TRIGGER core_quick_exit_settings_created
AFTER INSERT OR DELETE ON core_settings
FOR EACH ROW EXECUTE FUNCTION core_quick_exit_bump_facility();
CREATE TRIGGER core_quick_exit_settings_changed
AFTER UPDATE ON core_settings
FOR EACH ROW WHEN (
    OLD.shoulder_surfing_protection_enabled IS DISTINCT FROM NEW.shoulder_surfing_protection_enabled
    OR OLD.quick_exit_url IS DISTINCT FROM NEW.quick_exit_url
    OR OLD.privacy_screen_on_blur IS DISTINCT FROM NEW.privacy_screen_on_blur
    OR OLD.facility_id IS DISTINCT FROM NEW.facility_id
) EXECUTE FUNCTION core_quick_exit_bump_facility();
CREATE TRIGGER core_quick_exit_user_changed
AFTER UPDATE ON core_user
FOR EACH ROW WHEN (
    OLD.show_quick_exit_button IS DISTINCT FROM NEW.show_quick_exit_button
    OR OLD.facility_id IS DISTINCT FROM NEW.facility_id
) EXECUTE FUNCTION core_quick_exit_bump_facility();
"""
REVERSE = """
DROP TRIGGER core_quick_exit_user_changed ON core_user;
DROP TRIGGER core_quick_exit_settings_changed ON core_settings;
DROP TRIGGER core_quick_exit_settings_created ON core_settings;
DROP FUNCTION core_quick_exit_bump_facility();
DROP TRIGGER core_quick_exit_facility_revision ON core_facility;
DROP FUNCTION core_quick_exit_facility_revision();
DROP SEQUENCE core_quick_exit_revision_seq;
"""


class Migration(migrations.Migration):
    dependencies = [("core", "0261_settings_shoulder_surfing_protection")]
    operations = [
        migrations.AddField(
            model_name="facility",
            name="quick_exit_revision",
            field=models.BigIntegerField(default=0, editable=False),
        ),
        migrations.RunSQL(FORWARD, REVERSE),
    ]
