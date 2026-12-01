"""Migration 0254 creates the person list collation de_natural (Refs #2983).

The collation is no table: dropping the tables and the migration records leaves
it in place. Restoring a dump from before 0254 with ``pg_restore --clean
--if-exists`` into a database that already ran 0254 (the dev restore in
``dev-ops/deploy/backup.sh`` and ``docs/dev/dev-deployment.md``) does exactly
that, and the next ``migrate`` runs 0254 again. The migration therefore creates
the collation only where it is missing, like ``TrigramExtension`` in 0055.
"""

import pytest
from django.db import connection, transaction
from django.db.models.functions import Collate
from django.db.utils import ProgrammingError
from django_test_migrations.contrib.unittest_case import MigratorTestCase

COLLATION = "de_natural"
BEFORE = ("core", "0253_feature_time_budget")
COLLATION_MIGRATION = ("core", "0254_person_list_collation")
NAMES = ["Zora", "anna", "Ärger", "Stern-10", "Stern-2"]
GERMAN_ORDER = ["anna", "Ärger", "Stern-2", "Stern-10", "Zora"]


def collation_rows():
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT collprovider, colllocale, collisdeterministic FROM pg_collation WHERE collname = %s",
            [COLLATION],
        )
        return cursor.fetchall()


def create_people(apps):
    Organization = apps.get_model("core", "Organization")
    Facility = apps.get_model("core", "Facility")
    Client = apps.get_model("core", "Client")
    facility = Facility.objects.create(organization=Organization.objects.create(name="Mig-0254-Org"), name="Mig-0254")
    for name in NAMES:
        Client.objects.create(facility=facility, pseudonym=name)


def german_order(apps):
    Client = apps.get_model("core", "Client")
    return list(Client.objects.order_by(Collate("pseudonym", COLLATION), "pk").values_list("pseudonym", flat=True))


class TestMigrate0254OverACollationLeftByARestore(MigratorTestCase):
    """A restore of a dump from before 0254 keeps the collation; 0254 runs again."""

    migrate_from = BEFORE
    migrate_to = COLLATION_MIGRATION

    def prepare(self):
        create_people(self.old_state.apps)
        # The migrator dropped the tables and the records of 0254, but usually not
        # the collation; make sure it is there, as after the restore.
        with connection.cursor() as cursor:
            cursor.execute(f"CREATE COLLATION IF NOT EXISTS \"{COLLATION}\" (provider = icu, locale = 'de-u-kn')")
        assert collation_rows() == [("i", "de-u-kn", True)]

    def test_the_migration_keeps_the_collation_and_records_itself(self):
        assert collation_rows() == [("i", "de-u-kn", True)]
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT count(*) FROM django_migrations WHERE app = %s AND name = %s", list(COLLATION_MIGRATION)
            )
            assert cursor.fetchone() == (1,)
        assert german_order(self.new_state.apps) == GERMAN_ORDER


class TestMigrate0254Backward(MigratorTestCase):
    """Forward, backward to 0253, forward again."""

    migrate_from = COLLATION_MIGRATION
    migrate_to = BEFORE

    def prepare(self):
        assert collation_rows() == [("i", "de-u-kn", True)]
        create_people(self.old_state.apps)

    def test_backward_drops_the_collation_and_forward_creates_it_again(self):
        assert collation_rows() == []
        Client = self.new_state.apps.get_model("core", "Client")
        # The person list of 0253 sorts by the database default collation.
        old_list = list(Client.objects.order_by("pseudonym", "pk").values_list("pseudonym", flat=True))
        assert sorted(old_list) == sorted(NAMES)
        with pytest.raises(ProgrammingError, match=f'collation "{COLLATION}" for encoding "UTF8" does not exist'):
            with transaction.atomic():
                german_order(self.new_state.apps)

        forward = self._migrator.apply_tested_migration(COLLATION_MIGRATION)

        assert collation_rows() == [("i", "de-u-kn", True)]
        assert german_order(forward.apps) == GERMAN_ORDER
