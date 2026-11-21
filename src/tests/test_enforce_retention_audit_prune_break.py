"""An audit prune aborted for an integrity break must not end as a successful run (Refs #3029)."""

from datetime import timedelta
from io import StringIO
from unittest.mock import patch

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import transaction
from django.utils import timezone

from core.management.commands import enforce_retention
from core.models import AuditLog
from core.services.system import bypass_replication_triggers

pytestmark = pytest.mark.django_db


def _expired_chain_with_a_missing_row(facility):
    old = timezone.now() - timedelta(days=1200)
    rows = [
        AuditLog.objects.create(facility=facility, action=AuditLog.Action.LOGIN, timestamp=old + timedelta(seconds=i))
        for i in range(3)
    ]
    with transaction.atomic(), bypass_replication_triggers():
        AuditLog.objects.filter(pk=rows[1].pk).delete()
    return rows


def _run():
    stdout, stderr = StringIO(), StringIO()
    with (
        patch.object(
            enforce_retention, "cleanup_stale_proposals", wraps=enforce_retention.cleanup_stale_proposals
        ) as later_step,
        pytest.raises(CommandError),
    ):
        call_command("enforce_retention", stdout=stdout, stderr=stderr)
    return stdout.getvalue(), stderr.getvalue(), later_step


def test_facility_prune_break_fails_the_run_after_the_other_steps(facility, settings_obj):
    rows = _expired_chain_with_a_missing_row(facility)

    stdout, stderr, later_step = _run()

    assert AuditLog.objects.filter(pk__in=[rows[0].pk, rows[2].pk]).count() == 2
    assert not AuditLog.objects.filter(action=AuditLog.Action.RETENTION_RUN_COMPLETED).exists()
    assert "failed_facilities=1" in stdout
    assert facility.name in stderr
    later_step.assert_called_once_with(facility)


def test_system_chain_prune_break_fails_the_run(facility, settings_obj):
    _expired_chain_with_a_missing_row(None)

    stdout, stderr, later_step = _run()

    assert not AuditLog.objects.filter(action=AuditLog.Action.RETENTION_RUN_COMPLETED).exists()
    assert "processed=1" in stdout
    assert "System audit chain" in stderr
    later_step.assert_called_once_with(facility)
