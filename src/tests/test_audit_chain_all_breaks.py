"""``verify_chain`` reports every break, so tampering after a known break stays visible (Refs #3029)."""

from io import StringIO

import pytest
from django.core.management import call_command
from django.db import transaction

from core.models import AuditLog
from core.services.audit import audit_event
from core.services.audit import chain as chain_mod
from core.services.audit.chain import verify_chain
from core.services.system import bypass_replication_triggers

pytestmark = pytest.mark.django_db

LINKAGE = "prev_hash linkage break (row deleted/inserted)"
MISMATCH = "entry_hash mismatch (in-place tampering)"


def _delete(row):
    with transaction.atomic(), bypass_replication_triggers():
        AuditLog.objects.filter(pk=row.pk).delete()


def _edit(row):
    with transaction.atomic(), bypass_replication_triggers():
        AuditLog.objects.filter(pk=row.pk).update(detail={"count": 99})


def _chain_with_old_break(facility, user):
    """Six rows, the second one removed long ago: the known break sits at the third row."""
    rows = [
        audit_event(AuditLog.Action.CLIENT_UPDATE, user=user, facility=facility, detail={"count": 1}) for _ in range(6)
    ]
    _delete(rows[1])
    return rows


def test_tampering_after_a_known_break_changes_the_result(facility, staff_user):
    rows = _chain_with_old_break(facility, staff_user)
    old_only = verify_chain(facility)

    _edit(rows[4])
    both = verify_chain(facility)

    assert both != old_only
    assert old_only.breaks == [(str(rows[2].pk), LINKAGE)]
    assert old_only.rows_checked == 5
    assert both.ok is False
    assert (both.first_break_id, both.reason) == (str(rows[2].pk), LINKAGE)
    assert both.breaks == [(str(rows[2].pk), LINKAGE), (str(rows[4].pk), MISMATCH)]
    assert both.break_count == 2
    assert both.rows_checked == 5


def test_a_missing_row_is_reported_once_and_a_second_one_separately(facility, staff_user):
    rows = _chain_with_old_break(facility, staff_user)
    _delete(rows[3])

    result = verify_chain(facility)

    assert result.breaks == [(str(rows[2].pk), LINKAGE), (str(rows[4].pk), LINKAGE)]


def test_listed_breaks_are_bounded_but_all_are_counted(facility, staff_user, monkeypatch):
    monkeypatch.setattr(chain_mod, "_MAX_LISTED_BREAKS", 1)
    rows = _chain_with_old_break(facility, staff_user)
    _edit(rows[4])

    result = verify_chain(facility)

    assert result.breaks == [(str(rows[2].pk), LINKAGE)]
    assert result.break_count == 2


def test_command_prints_every_break_and_writes_no_success_marker(facility, staff_user):
    rows = _chain_with_old_break(facility, staff_user)
    _edit(rows[4])
    stderr = StringIO()

    with pytest.raises(SystemExit) as exc:
        call_command("verify_audit_chain", stdout=StringIO(), stderr=stderr)

    assert exc.value.code == 1
    output = stderr.getvalue()
    assert f"{rows[2].pk} — {LINKAGE}" in output
    assert f"{rows[4].pk} — {MISMATCH}" in output
    assert "2 Bruch/Brüche" in output
    assert not AuditLog.objects.filter(action=AuditLog.Action.AUDIT_CHAIN_VERIFIED).exists()
