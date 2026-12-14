"""Expired rows must keep an open anchored-tail break visible (Refs #3035)."""

from datetime import timedelta

import pytest
from django.utils import timezone

from core.models import AuditLog
from core.retention.audit_pruning import prune_auditlog
from core.services.audit.acknowledgement import acknowledge_chain_break
from core.services.audit.chain import REASON_ANCHOR_UNVERIFIED, verify_chain
from core.services.audit.hwm import HighWaterMarkStore
from tests.test_audit_chain_acknowledgement import LINKAGE, MISMATCH, _acknowledge, _edit
from tests.test_audit_prune_anchored_tail import _anchor

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("anchor_state", ["current", "invalid", "missing", "no-entry"])
def test_prune_preserves_tail_until_its_separate_anchor_break_is_acknowledged(
    facility, settings_obj, super_admin_user, settings, tmp_path, anchor_state
):
    settings_obj.auditlog_retention_months = 12
    settings_obj.save()
    now = timezone.now()
    tail = AuditLog.objects.create(
        facility=facility,
        action=AuditLog.Action.LOGIN,
        timestamp=now - timedelta(days=500),
    )
    _anchor(settings, tmp_path, facility, tail)
    store = HighWaterMarkStore.load(settings.AUDIT_HWM_PATH)
    _edit(tail)

    # The hash mismatch and its following link have each been reviewed.
    # Only the independently anchored tail remains open.
    first_ack = _acknowledge(facility, tail, MISMATCH, super_admin_user)
    _acknowledge(facility, first_ack, LINKAGE, super_admin_user)
    expected = [(str(tail.pk), REASON_ANCHOR_UNVERIFIED)]
    assert verify_chain(facility).ok
    assert verify_chain(facility, hwm=store).breaks == expected

    anchor = tmp_path / "hwm.json"
    if anchor_state == "invalid":
        anchor.write_text("invalid")
    elif anchor_state == "missing":
        anchor.unlink()
    elif anchor_state == "no-entry":
        HighWaterMarkStore(path=str(anchor), chains={}).save()
    result = prune_auditlog(facility, settings_obj, now=now)

    assert result == {"count": 0, "integrity_break": str(tail.pk)}
    assert AuditLog.objects.filter(pk=tail.pk).exists()
    assert not AuditLog.objects.filter(facility=facility, action=AuditLog.Action.AUDIT_PRUNE_CHECKPOINT).exists()
    assert verify_chain(facility, hwm=store).breaks == expected

    if anchor_state != "current":
        return
    shown = verify_chain(facility, hwm=store)
    key = expected[0]
    acknowledge_chain_break(
        facility,
        row_id=key[0],
        fingerprint=shown.fingerprints[key],
        predecessor_hash=shown.predecessors[key],
        justification="Checked against backup",
        user=super_admin_user,
        hwm=store,
    )
    assert verify_chain(facility, hwm=store).ok
    assert prune_auditlog(facility, settings_obj, now=now)["count"] == 1
    assert not AuditLog.objects.filter(pk=tail.pk).exists()
    assert verify_chain(facility, hwm=store).ok
