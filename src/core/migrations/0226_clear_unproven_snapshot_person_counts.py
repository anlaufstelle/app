"""Clear person counts that may have been inferred by the original 0128 backfill (Refs #3074)."""

from itertools import batched

from django.db import migrations
from django.db.migrations.recorder import MigrationRecorder

from core.utils.migration_guards import assert_migration_role_bypasses_rls

BATCH_SIZE = 500


def _clear_age_rows(summary):
    changed = False
    for row in summary.get("by_age_cluster") or []:
        if isinstance(row, dict) and row.get("persons") is not None and row.get("count") != 0:
            row["persons"] = None
            changed = True
    return changed


def _changed_snapshots(queryset):
    for snapshot in queryset.iterator(chunk_size=BATCH_SIZE):
        data = snapshot.data
        counts = data.get("by_contact_stage") or {}
        stages = data.get("persons_by_contact_stage") or {}
        changed = False
        for stage, persons in stages.items():
            if persons is not None and counts.get(stage) != 0:
                stages[stage] = None
                changed = True
        dashboard_changed = _clear_age_rows(data)
        report_changed = _clear_age_rows(snapshot.backend_data.get("sample-report-1") or {})
        if changed or dashboard_changed or report_changed:
            yield snapshot


def clear_unproven_counts(apps, schema_editor):
    assert_migration_role_bypasses_rls(schema_editor)
    database = schema_editor.connection
    cutoff = (
        MigrationRecorder(database)
        .migration_qs.filter(app="core", name="0128_backfill_snapshot_person_counts")
        .values_list("applied", flat=True)
        .first()
    )
    if cutoff is None:
        return
    # 0128 used bulk_update without touching updated_at. Later recomputations calculate person counts from scratch.
    snapshots = apps.get_model("core", "StatisticsSnapshot").objects.using(database.alias)
    candidates = snapshots.filter(updated_at__lte=cutoff).order_by("pk").select_for_update()
    for batch in batched(_changed_snapshots(candidates), BATCH_SIZE):
        snapshots.bulk_update(batch, ["data", "backend_data"])


class Migration(migrations.Migration):
    dependencies = [("core", "0225_workitem_saved_views")]
    operations = [migrations.RunPython(clear_unproven_counts, migrations.RunPython.noop)]
