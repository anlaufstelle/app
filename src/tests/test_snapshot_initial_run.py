"""One initial statistics snapshot run after installation and migrations (Refs #2922).

The migrate job calls ``create_statistics_snapshots --initial``. It runs a full
installation run until one succeeded and is a no-op afterwards, so updates and
restarts do not repeat it. A failed run leaves no success marker and is repeated
by the next migrate job.
"""

from __future__ import annotations

import re
from datetime import timedelta
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import pytest
from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from core.models import AuditLog
from core.services.compliance import ComplianceStatus
from core.services.compliance.cron import (
    SNAPSHOT_SCHEDULE_DAY,
    SNAPSHOT_SCHEDULE_TIME,
    _snapshot_checks,
    has_successful_snapshot_run,
)
from tests._job_run_helpers import SUCCESSFUL_JOB_RUN

REPO_ROOT = Path(__file__).resolve().parents[2]
SNAPSHOT = "core.management.commands.create_statistics_snapshots.create_or_update_snapshot"
ACTION = AuditLog.Action.SNAPSHOT_RUN_COMPLETED


def _initial(**options) -> str:
    out = StringIO()
    call_command("create_statistics_snapshots", initial=True, stdout=out, **options)
    return out.getvalue()


def _markers():
    return AuditLog.objects.filter(action=ACTION)


def _held_initial_locks() -> int:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND classid = 2922 "
            "AND pid = pg_backend_pid() AND granted"
        )
        return cursor.fetchone()[0]


@pytest.mark.django_db
class TestInitialRun:
    def test_first_run_writes_a_real_success_marker(self, facility, settings_obj):
        with patch(SNAPSHOT, return_value=None) as snapshot:
            output = _initial()

        assert snapshot.called
        assert "Initial run: no successful installation run yet" in output
        marker = _markers().get()
        assert marker.facility is None
        assert marker.detail["job_run"] == {
            "scope": "installation",
            "status": "success",
            "processed": 1,
            "skipped": 0,
            "failed": 0,
        }
        assert has_successful_snapshot_run()
        assert _snapshot_checks()[0].status == ComplianceStatus.OK

    def test_update_or_restart_does_not_repeat_it(self, facility, settings_obj):
        with patch(SNAPSHOT, return_value=None):
            _initial()
        with patch(SNAPSHOT, return_value=None) as snapshot:
            output = _initial()

        snapshot.assert_not_called()
        assert "Initial run skipped" in output
        assert _markers().count() == 1

    def test_a_cron_success_makes_it_a_no_op_and_keeps_its_age(self, facility, settings_obj):
        AuditLog.objects.create(
            action=ACTION,
            facility=None,
            timestamp=timezone.now() - timedelta(days=90),
            detail={"job_run": SUCCESSFUL_JOB_RUN},
        )
        with patch(SNAPSHOT, return_value=None) as snapshot:
            _initial()

        snapshot.assert_not_called()
        assert _markers().count() == 1
        # A dead cron stays visible: the initial run does not refresh an old success.
        assert _snapshot_checks()[0].status == ComplianceStatus.CRITICAL

    def test_a_legacy_marker_without_run_scope_does_not_count(self, facility, settings_obj):
        AuditLog.objects.create(action=ACTION, facility=None, detail={"snapshots": 3})
        with patch(SNAPSHOT, return_value=None) as snapshot:
            _initial()

        assert snapshot.called
        assert _markers().filter(detail__job_run__status="success").count() == 1

    def test_a_failed_run_leaves_no_marker_and_the_next_call_repeats_it(self, facility, settings_obj):
        with patch(SNAPSHOT, side_effect=RuntimeError("backend down")), pytest.raises(CommandError):
            _initial()

        assert not has_successful_snapshot_run()
        assert _held_initial_locks() == 0
        assert _snapshot_checks()[0].status in {ComplianceStatus.UNKNOWN, ComplianceStatus.WARNING}

        with patch(SNAPSHOT, return_value=None) as snapshot:
            _initial()

        assert snapshot.called
        assert has_successful_snapshot_run()

    def test_a_skipped_facility_is_no_success(self, facility):
        """Without a settings row the run is partial (#2583) and stays pending for the next call.

        The command fails, so the migrate job prints its warning instead of passing silently.
        """
        with pytest.raises(CommandError, match="Initial run incomplete"):
            _initial()

        assert not has_successful_snapshot_run()
        assert _held_initial_locks() == 0

    def test_runs_under_its_own_advisory_lock(self, facility, settings_obj):
        with patch(SNAPSHOT, return_value=None), CaptureQueriesContext(connection) as queries:
            _initial()

        sql = [query["sql"] for query in queries]
        assert sql[0] == "SELECT pg_advisory_lock(2922, 0)"
        assert sql[-1] == "SELECT pg_advisory_unlock(2922, 0)"
        assert _held_initial_locks() == 0

    @pytest.mark.parametrize(
        "options",
        [{"dry_run": True}, {"backfill": True}, {"year": 2026, "month": 10}, {"month": 10}],
    )
    def test_rejects_partial_or_preview_options(self, facility, settings_obj, options):
        with patch(SNAPSHOT, return_value=None) as snapshot, pytest.raises(CommandError, match="--initial"):
            _initial(**options)

        snapshot.assert_not_called()
        assert not _markers().exists()

    def test_rejects_a_facility_filter(self, facility, settings_obj):
        with pytest.raises(CommandError, match="--initial"):
            _initial(facility=facility.name)

        assert not _markers().exists()


@pytest.mark.architecture
class TestDeployWiring:
    """Read deploy files outside the mutation copy, hence the architecture marker."""

    def test_migrate_job_runs_the_initial_run_after_migrations_inside_its_lock(self):
        script = (REPO_ROOT / "docker-migrate.sh").read_text(encoding="utf-8")
        call = script.index('"create_statistics_snapshots", "--initial"')
        assert script.index('"migrate", "--noinput"') < script.index('"normalize_db_ownership"') < call
        assert call < script.index('cursor.execute("SELECT pg_advisory_unlock(1)")')
        # Only after a successful migration, and a failed initial run does not fail the deploy.
        assert re.search(r"if result\.returncode == 0:\s+initial = subprocess\.run", script)
        assert "result = initial" not in script

    def test_schedule_constants_match_the_shipped_crontab(self):
        crontab = (REPO_ROOT / "deploy" / "crontab").read_text(encoding="utf-8")
        line = next(
            row
            for row in crontab.splitlines()
            if row.endswith("python manage.py create_statistics_snapshots") and not row.startswith("#")
        )
        expected = f"{SNAPSHOT_SCHEDULE_TIME.minute} {SNAPSHOT_SCHEDULE_TIME.hour} {SNAPSHOT_SCHEDULE_DAY} * *"
        assert line.split(" python ")[0] == expected

    def test_schedule_zone_is_the_cron_default(self):
        compose = (REPO_ROOT / "docker-compose.prod.yml").read_text(encoding="utf-8")
        assert f"TZ: ${{TZ:-{settings.TIME_ZONE}}}" in compose
