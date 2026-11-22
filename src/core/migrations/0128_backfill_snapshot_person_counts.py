"""Mark unproven historical person counts as unknown (Refs #1770, #3074)."""

from itertools import batched

from django.db import migrations

from core.utils.migration_guards import assert_migration_role_bypasses_rls

# Batch-Groesse fuer Lesen (Server-Cursor) und Schreiben — Muster ``0122``/``0123``.
_BATCH_SIZE = 500

_PERSONS_KEY = "persons"
_STAGE_PERSONS_KEY = "persons_by_contact_stage"
_SAMPLE_REPORT_KEY = "sample-report-1"
_STAGE_KEYS = ("anonym", "identifiziert", "qualifiziert")


def _backfilled_age_rows(rows):
    return [
        {**row, _PERSONS_KEY: 0 if row.get("count") == 0 else None}
        if isinstance(row, dict) and _PERSONS_KEY not in row
        else row
        for row in rows
    ]


def _needs_backfill(snapshot):
    data = snapshot.data or {}
    if _STAGE_PERSONS_KEY not in data and isinstance(data.get("by_contact_stage"), dict):
        return True
    rows = list(data.get("by_age_cluster") or [])
    rows += list((snapshot.backend_data or {}).get(_SAMPLE_REPORT_KEY, {}).get("by_age_cluster") or [])
    return any(isinstance(row, dict) and _PERSONS_KEY not in row for row in rows)


def _candidates(StatisticsSnapshot):
    for snapshot in StatisticsSnapshot.objects.iterator(chunk_size=_BATCH_SIZE):
        if not _needs_backfill(snapshot):
            continue

        data = dict(snapshot.data or {})
        if isinstance(data.get("by_contact_stage"), dict) and _STAGE_PERSONS_KEY not in data:
            data[_STAGE_PERSONS_KEY] = {
                stage: 0 if data["by_contact_stage"].get(stage) == 0 else None for stage in _STAGE_KEYS
            }
        if "by_age_cluster" in data:
            data["by_age_cluster"] = _backfilled_age_rows(data["by_age_cluster"] or [])
        snapshot.data = data

        backend_data = dict(snapshot.backend_data or {})
        sample = backend_data.get(_SAMPLE_REPORT_KEY)
        if isinstance(sample, dict) and "by_age_cluster" in sample:
            sample_rows = _backfilled_age_rows(sample["by_age_cluster"] or [])
            backend_data[_SAMPLE_REPORT_KEY] = {**sample, "by_age_cluster": sample_rows}
        snapshot.backend_data = backend_data

        yield snapshot


def backfill_person_counts(apps, schema_editor):
    assert_migration_role_bypasses_rls(schema_editor)
    StatisticsSnapshot = apps.get_model("core", "StatisticsSnapshot")
    for batch in batched(_candidates(StatisticsSnapshot), _BATCH_SIZE):
        StatisticsSnapshot.objects.bulk_update(batch, ["data", "backend_data"])


def _stripped(StatisticsSnapshot):
    for snapshot in StatisticsSnapshot.objects.iterator(chunk_size=_BATCH_SIZE):
        data = dict(snapshot.data or {})
        touched = data.pop(_STAGE_PERSONS_KEY, None) is not None
        rows = data.get("by_age_cluster")
        if isinstance(rows, list):
            stripped = [
                {k: v for k, v in row.items() if k != _PERSONS_KEY} if isinstance(row, dict) else row for row in rows
            ]
            touched = touched or stripped != rows
            data["by_age_cluster"] = stripped

        backend_data = dict(snapshot.backend_data or {})
        sample = backend_data.get(_SAMPLE_REPORT_KEY)
        if isinstance(sample, dict) and isinstance(sample.get("by_age_cluster"), list):
            stripped = [
                {k: v for k, v in row.items() if k != _PERSONS_KEY} if isinstance(row, dict) else row
                for row in sample["by_age_cluster"]
            ]
            touched = touched or stripped != sample["by_age_cluster"]
            backend_data[_SAMPLE_REPORT_KEY] = {**sample, "by_age_cluster": stripped}

        if not touched:
            continue
        snapshot.data = data
        snapshot.backend_data = backend_data
        yield snapshot


def strip_person_counts(apps, schema_editor):
    assert_migration_role_bypasses_rls(schema_editor)
    StatisticsSnapshot = apps.get_model("core", "StatisticsSnapshot")
    for batch in batched(_stripped(StatisticsSnapshot), _BATCH_SIZE):
        StatisticsSnapshot.objects.bulk_update(batch, ["data", "backend_data"])


class Migration(migrations.Migration):
    dependencies = [("core", "0127_rls_offline_client_revocation")]

    operations = [
        migrations.RunPython(backfill_person_counts, strip_person_counts),
    ]
