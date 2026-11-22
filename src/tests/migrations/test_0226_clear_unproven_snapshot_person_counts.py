"""The repair clears counts predating 0128 and preserves freshly counted snapshots."""

import importlib
from datetime import timedelta

import pytest
from django.db import connection, transaction
from django.db.migrations.recorder import MigrationRecorder

from core.models import StatisticsSnapshot

repair = importlib.import_module("core.migrations.0226_clear_unproven_snapshot_person_counts")


@pytest.mark.django_db
def test_repair_clears_only_counts_that_may_have_been_backfilled(facility):
    from django.apps import apps

    counts = {"anonym": 0, "identifiziert": 2}
    clusters = [{"cluster": "18_26", "count": 2, "persons": 2}]
    cutoff = (
        MigrationRecorder(connection).migration_qs.get(app="core", name="0128_backfill_snapshot_person_counts").applied
    )
    old, fresh = [
        StatisticsSnapshot.objects.create(
            facility=facility,
            year=2025,
            month=month,
            data={
                "by_contact_stage": {"anonym": 0, "identifiziert": 3},
                "persons_by_contact_stage": counts.copy(),
                "by_age_cluster": [row.copy() for row in clusters],
            },
            backend_data={"sample-report-1": {"by_age_cluster": [row.copy() for row in clusters]}},
        )
        for month in (1, 2)
    ]
    old_update = cutoff - timedelta(seconds=1)
    StatisticsSnapshot.objects.filter(pk=old.pk).update(updated_at=old_update)
    StatisticsSnapshot.objects.filter(pk=fresh.pk).update(updated_at=cutoff + timedelta(seconds=1))

    with transaction.atomic(), connection.schema_editor(atomic=False) as editor:
        repair.clear_unproven_counts(apps, editor)

    old.refresh_from_db()
    fresh.refresh_from_db()
    assert old.data["persons_by_contact_stage"] == {"anonym": 0, "identifiziert": None}
    assert old.data["by_age_cluster"][0]["persons"] is None
    assert old.backend_data["sample-report-1"]["by_age_cluster"][0]["persons"] is None
    assert old.updated_at == old_update
    assert fresh.data["persons_by_contact_stage"] == counts
    assert fresh.data["by_age_cluster"] == clusters
    assert fresh.backend_data["sample-report-1"]["by_age_cluster"] == clusters
