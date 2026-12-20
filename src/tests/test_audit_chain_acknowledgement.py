"""Acknowledging a known break of an audit chain (Refs #3035).

An acknowledgement is an authenticated audit row in the chain it concerns. It
covers exactly the break it names; any other break keeps the chain red.
"""

import ast
import json
from datetime import timedelta
from io import StringIO
from pathlib import Path

import pytest
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import connection, transaction
from django.utils import timezone

from core.models import AuditLog
from core.retention.audit_pruning import prune_auditlog
from core.services.audit import audit_event
from core.services.audit.acknowledgement import acknowledge_chain_break
from core.services.audit.chain import verify_chain
from core.services.audit.hwm import HighWaterMarkStore
from core.services.system import bypass_replication_triggers

pytestmark = pytest.mark.django_db

LINKAGE = "prev_hash linkage break (row deleted/inserted)"
MISMATCH = "entry_hash mismatch (in-place tampering)"


def _delete(row):
    with transaction.atomic(), bypass_replication_triggers():
        AuditLog.objects.filter(pk=row.pk).delete()


def _edit(row, count=99):
    with transaction.atomic(), bypass_replication_triggers():
        AuditLog.objects.filter(pk=row.pk).update(detail={"count": count})


def _rows(facility, user, n=6):
    return [
        audit_event(AuditLog.Action.CLIENT_UPDATE, user=user, facility=facility, detail={"count": i}) for i in range(n)
    ]


def _acknowledge(facility, row, reason, user, justification="Restore from backup on 01.12."):
    shown = verify_chain(facility)
    key = (str(row.pk), reason)
    return acknowledge_chain_break(
        facility,
        row_id=key[0],
        fingerprint=shown.fingerprints[key],
        predecessor_hash=shown.predecessors[key],
        justification=justification,
        user=user,
    )


# ---------------------------------------------------------------------------
# verify_chain
# ---------------------------------------------------------------------------


def test_acknowledged_break_no_longer_counts(facility, staff_user, super_admin_user):
    rows = _rows(facility, staff_user)
    _delete(rows[1])
    assert verify_chain(facility).ok is False

    _acknowledge(facility, rows[2], LINKAGE, super_admin_user)
    result = verify_chain(facility)

    assert result.ok is True
    assert result.breaks == []
    assert result.break_count == 0
    assert [(item.row_id, item.reason) for item in result.acknowledged] == [(str(rows[2].pk), LINKAGE)]


def test_second_unacknowledged_break_keeps_the_chain_red(facility, staff_user, super_admin_user):
    rows = _rows(facility, staff_user)
    _delete(rows[1])
    _edit(rows[4])
    _acknowledge(facility, rows[2], LINKAGE, super_admin_user)

    result = verify_chain(facility)

    assert result.ok is False
    assert result.breaks == [(str(rows[4].pk), MISMATCH)]
    assert result.break_count == 1
    assert [(item.row_id, item.reason) for item in result.acknowledged] == [(str(rows[2].pk), LINKAGE)]


def test_break_after_the_acknowledgement_keeps_the_chain_red(facility, staff_user, super_admin_user):
    rows = _rows(facility, staff_user)
    _delete(rows[1])
    _acknowledge(facility, rows[2], LINKAGE, super_admin_user)
    later = audit_event(AuditLog.Action.CLIENT_UPDATE, user=staff_user, facility=facility, detail={"count": 7})
    _edit(later)

    result = verify_chain(facility)

    assert result.ok is False
    assert result.breaks == [(str(later.pk), MISMATCH)]


def test_deleting_the_predecessor_of_an_acknowledged_gap_is_a_new_break(facility, staff_user, super_admin_user):
    rows = _rows(facility, staff_user)
    _delete(rows[2])
    _acknowledge(facility, rows[3], LINKAGE, super_admin_user)
    assert verify_chain(facility).ok is True

    _delete(rows[1])
    result = verify_chain(facility)

    assert result.ok is False
    assert result.breaks == [(str(rows[3].pk), LINKAGE)]


def test_editing_an_acknowledged_row_again_is_a_new_break(facility, staff_user, super_admin_user):
    rows = _rows(facility, staff_user)
    _edit(rows[3], count=50)
    _acknowledge(facility, rows[3], MISMATCH, super_admin_user)
    # The stored hash of the edited row proves no link: the next one is
    # acknowledged on its own.
    _acknowledge(facility, rows[4], LINKAGE, super_admin_user, justification="Link after the edited row")
    assert verify_chain(facility).ok is True

    _edit(rows[3], count=51)
    result = verify_chain(facility)

    assert result.ok is False
    assert result.breaks == [(str(rows[3].pk), MISMATCH)]


def test_acknowledgement_covers_only_its_own_chain(facility, other_facility, staff_user, super_admin_user):
    rows = _rows(facility, staff_user)
    foreign = _rows(other_facility, None)
    _delete(rows[1])
    _delete(foreign[1])
    ack = _acknowledge(facility, rows[2], LINKAGE, super_admin_user)

    assert ack.facility_id == facility.pk
    assert verify_chain(facility).ok is True
    foreign_result = verify_chain(other_facility)
    assert foreign_result.ok is False
    assert foreign_result.breaks == [(str(foreign[2].pk), LINKAGE)]


def test_system_chain_break_can_be_acknowledged(staff_user, super_admin_user):
    rows = _rows(None, None)
    _delete(rows[1])
    ack = _acknowledge(None, rows[2], LINKAGE, super_admin_user)

    assert ack.facility_id is None
    assert verify_chain(None).ok is True


def test_tampered_acknowledgement_does_not_cover_the_break(facility, staff_user, super_admin_user):
    rows = _rows(facility, staff_user)
    _delete(rows[1])
    ack = _acknowledge(facility, rows[2], LINKAGE, super_admin_user)
    with transaction.atomic(), bypass_replication_triggers():
        AuditLog.objects.filter(pk=ack.pk).update(detail={**ack.detail, "justification": "changed"})

    result = verify_chain(facility)

    assert result.ok is False
    assert (str(rows[2].pk), LINKAGE) in result.breaks
    assert (str(ack.pk), MISMATCH) in result.breaks
    assert result.acknowledged == []


def test_unhashed_row_can_be_acknowledged(facility, staff_user, super_admin_user):
    rows = _rows(facility, staff_user, n=3)
    with transaction.atomic(), bypass_replication_triggers():
        AuditLog.objects.filter(pk=rows[1].pk).update(entry_hash="")
    reason = "unhashed row after chain start (inserted without hash)"
    _acknowledge(facility, rows[1], reason, super_admin_user)

    # The successor no longer links to a hashed row: a second break of its own.
    partly = verify_chain(facility)
    assert partly.breaks == [(str(rows[2].pk), LINKAGE)]
    assert [(item.row_id, item.reason) for item in partly.acknowledged] == [(str(rows[1].pk), reason)]

    _acknowledge(facility, rows[2], LINKAGE, super_admin_user)
    assert verify_chain(facility).ok is True


# ---------------------------------------------------------------------------
# acknowledge_chain_break
# ---------------------------------------------------------------------------


def test_acknowledgement_is_an_audit_row_with_who_what_and_why(facility, staff_user, super_admin_user):
    rows = _rows(facility, staff_user)
    _delete(rows[1])
    fingerprint = verify_chain(facility).fingerprints[(str(rows[2].pk), LINKAGE)]

    ack = acknowledge_chain_break(
        facility,
        row_id=str(rows[2].pk),
        fingerprint=fingerprint,
        predecessor_hash=rows[0].entry_hash,
        justification="  Restore from backup  ",
        user=super_admin_user,
        ip_address="10.0.0.5",
    )

    ack.refresh_from_db()
    assert ack.action == AuditLog.Action.AUDIT_CHAIN_BREAK_ACKNOWLEDGED
    assert ack.user_id == super_admin_user.pk
    assert ack.facility_id == facility.pk
    assert ack.target_type == "AuditLog"
    assert ack.target_id == str(rows[2].pk)
    assert ack.ip_address == "10.0.0.5"
    assert ack.detail == {
        "break_row_id": str(rows[2].pk),
        "break_reason": LINKAGE,
        "break_fingerprint": fingerprint,
        "predecessor_hash": rows[0].entry_hash,
        "justification": "Restore from backup",
    }


def test_acknowledging_a_gap_that_grew_since_it_was_shown_is_rejected(facility, staff_user, super_admin_user):
    rows = _rows(facility, staff_user)
    _delete(rows[2])
    shown = verify_chain(facility)
    key = (str(rows[3].pk), LINKAGE)
    _delete(rows[1])  # the gap grows between display and confirmation

    with pytest.raises(ValidationError) as exc:
        acknowledge_chain_break(
            facility,
            row_id=key[0],
            fingerprint=shown.fingerprints[key],
            predecessor_hash=shown.predecessors[key],
            justification="Restore",
            user=super_admin_user,
        )

    assert exc.value.code == "changed"
    assert not AuditLog.objects.filter(action=AuditLog.Action.AUDIT_CHAIN_BREAK_ACKNOWLEDGED).exists()
    assert verify_chain(facility).ok is False


def test_a_grown_gap_acknowledged_again_is_covered_by_the_newer_acknowledgement(facility, staff_user, super_admin_user):
    rows = _rows(facility, staff_user)
    _delete(rows[2])
    first = _acknowledge(facility, rows[3], LINKAGE, super_admin_user)
    _delete(rows[1])
    grown = verify_chain(facility)
    assert grown.breaks == [(str(rows[3].pk), LINKAGE)]  # the older acknowledgement does not cover it

    second = _acknowledge(facility, rows[3], LINKAGE, super_admin_user, justification="Second restore")
    result = verify_chain(facility)

    assert result.ok is True, result.breaks
    assert [item.ack_id for item in result.acknowledged] == [str(second.pk)]
    assert str(first.pk) != str(second.pk)


def _confirm_with_sql_log(facility, row, reason, user, monkeypatch, after_check=None):
    """Confirm ``row``'s break; return the SQL run and whether the full check ran under the lock."""
    from core.services.audit import acknowledgement as ack_mod

    shown = verify_chain(facility)
    key = (str(row.pk), reason)
    statements = []
    checks_under_lock = []
    original = ack_mod.verify_chain

    def spy(*args, **kwargs):
        checks_under_lock.append(any("pg_advisory_xact_lock" in sql for sql in statements))
        result = original(*args, **kwargs)
        if after_check is not None:
            after_check()
        return result

    def capture(execute, sql, params, many, context):
        statements.append(sql)
        return execute(sql, params, many, context)

    monkeypatch.setattr(ack_mod, "verify_chain", spy)
    with connection.execute_wrapper(capture):
        acknowledge_chain_break(
            facility,
            row_id=key[0],
            fingerprint=shown.fingerprints[key],
            predecessor_hash=shown.predecessors[key],
            justification="Restore",
            user=user,
        )
    return statements, checks_under_lock


def test_confirmation_checks_the_chain_before_taking_its_lock(facility, staff_user, super_admin_user, monkeypatch):
    rows = _rows(facility, staff_user, n=40)
    _delete(rows[20])

    statements, checks_under_lock = _confirm_with_sql_log(facility, rows[21], LINKAGE, super_admin_user, monkeypatch)

    # The full check streams the whole chain; regular writers of the chain
    # must not wait for it.
    assert checks_under_lock == [False]
    lock_at = next(i for i, sql in enumerate(statements) if "pg_advisory_xact_lock" in sql)
    # Under the lock: constant-size reads (row, predecessor, checkpoints,
    # acknowledgements) and the insert of the acknowledgement.
    under_lock = [sql for sql in statements[lock_at + 1 :] if "SAVEPOINT" not in sql]
    assert len(under_lock) <= 10, under_lock
    assert verify_chain(facility).ok is True


def test_confirmation_takes_only_the_chain_lock_and_waits_briefly(facility, staff_user, super_admin_user, monkeypatch):
    rows = _rows(facility, staff_user)
    _delete(rows[2])

    statements, _ = _confirm_with_sql_log(facility, rows[3], LINKAGE, super_admin_user, monkeypatch)

    lock_at = next(i for i, sql in enumerate(statements) if "pg_advisory_xact_lock" in sql)
    timeout_at = next(i for i, sql in enumerate(statements) if "lock_timeout" in sql)
    assert timeout_at < lock_at
    # Same order as every regular audit writer: chain lock, then the insert.
    # No table or row lock is taken before it.
    upper = [sql.upper() for sql in statements]
    assert not any("LOCK TABLE" in sql or " FOR UPDATE" in sql or " FOR SHARE" in sql for sql in upper)
    assert not any(" FOR KEY SHARE" in sql or " FOR NO KEY UPDATE" in sql for sql in upper)


def test_a_gap_that_grows_between_check_and_lock_is_not_acknowledged(
    facility, staff_user, super_admin_user, monkeypatch
):
    rows = _rows(facility, staff_user)
    _delete(rows[2])

    with pytest.raises(ValidationError) as exc:
        _confirm_with_sql_log(
            facility, rows[3], LINKAGE, super_admin_user, monkeypatch, after_check=lambda: _delete(rows[1])
        )

    assert exc.value.code == "changed"
    assert not AuditLog.objects.filter(action=AuditLog.Action.AUDIT_CHAIN_BREAK_ACKNOWLEDGED).exists()


def test_a_row_changed_between_check_and_lock_is_not_acknowledged(facility, staff_user, super_admin_user, monkeypatch):
    rows = _rows(facility, staff_user)
    _edit(rows[3])

    with pytest.raises(ValidationError) as exc:
        _confirm_with_sql_log(
            facility, rows[3], MISMATCH, super_admin_user, monkeypatch, after_check=lambda: _edit(rows[3], count=7)
        )

    assert exc.value.code == "not_open"
    assert not AuditLog.objects.filter(action=AuditLog.Action.AUDIT_CHAIN_BREAK_ACKNOWLEDGED).exists()


def _copy_hash(source, target):
    """Delete ``source`` and give ``target`` its stored hash, so the next link looks intact."""
    with transaction.atomic(), bypass_replication_triggers():
        AuditLog.objects.filter(pk=source.pk).delete()
        AuditLog.objects.filter(pk=target.pk).update(entry_hash=source.entry_hash)


def test_acknowledged_hash_mismatch_does_not_vouch_for_the_next_link(facility, staff_user, super_admin_user):
    rows = _rows(facility, staff_user)
    _copy_hash(rows[2], rows[1])
    assert verify_chain(facility).breaks == [(str(rows[1].pk), MISMATCH)]

    _acknowledge(facility, rows[1], MISMATCH, super_admin_user)
    result = verify_chain(facility)

    # The stored hash of a row whose own hash does not verify is no evidence
    # for the link after it: the deleted row behind it stays visible.
    assert result.ok is False
    assert result.breaks == [(str(rows[3].pk), LINKAGE)]
    _acknowledge(facility, rows[3], LINKAGE, super_admin_user, justification="Checked the restore")
    assert verify_chain(facility).ok is True


def test_acknowledged_hash_mismatch_does_not_vouch_for_the_anchored_chain_end(
    facility, staff_user, super_admin_user, settings, tmp_path
):
    settings.AUDIT_HWM_PATH = str(tmp_path / "hwm.json")
    rows = _rows(facility, staff_user, n=4)
    call_command("verify_audit_chain", stdout=StringIO(), stderr=StringIO())
    _copy_hash(rows[3], rows[2])  # tail cut off, the anchored hash moved into the row before
    _acknowledge(facility, rows[2], MISMATCH, super_admin_user)
    anchored = (tmp_path / "hwm.json").read_bytes()

    result = verify_chain(facility, hwm=HighWaterMarkStore.load(str(tmp_path / "hwm.json")))

    assert result.ok is False
    assert (str(rows[2].pk), "anchored chain end is a row whose entry_hash does not verify") in result.breaks
    with pytest.raises(SystemExit):
        call_command("verify_audit_chain", stdout=StringIO(), stderr=StringIO())
    assert (tmp_path / "hwm.json").read_bytes() == anchored


def test_work_under_the_lock_does_not_grow_with_checkpoints_and_acknowledgements(
    facility, staff_user, super_admin_user, monkeypatch
):
    import uuid

    from core.services.audit import chain as chain_mod

    rows = _rows(facility, staff_user)
    for i in range(30):
        audit_event(
            AuditLog.Action.AUDIT_PRUNE_CHECKPOINT,
            user=None,
            facility=facility,
            detail={"pruned_count": 1, "boundary_hash": f"{i:064x}", "boundary_hashes": [f"{i:064x}"]},
        )
    for _ in range(20):
        audit_event(
            AuditLog.Action.AUDIT_CHAIN_BREAK_ACKNOWLEDGED,
            user=None,
            facility=facility,
            detail={
                "break_row_id": str(uuid.uuid4()),
                "break_reason": LINKAGE,
                "break_fingerprint": "0" * 64,
                "predecessor_hash": "",
                "justification": "Other break",
            },
        )
    _delete(rows[2])
    statements = []
    hashed_under_lock = []
    original = chain_mod.compute_entry_hash

    def counting(row, prev_hash):
        if any("pg_advisory_xact_lock" in sql for sql in statements):
            hashed_under_lock.append(row.pk)
        return original(row, prev_hash)

    def capture(execute, sql, params, many, context):
        statements.append(sql)
        return execute(sql, params, many, context)

    shown = verify_chain(facility)
    key = (str(rows[3].pk), LINKAGE)
    monkeypatch.setattr(chain_mod, "compute_entry_hash", counting)
    with connection.execute_wrapper(capture):
        acknowledge_chain_break(
            facility,
            row_id=key[0],
            fingerprint=shown.fingerprints[key],
            predecessor_hash=shown.predecessors[key],
            justification="Restore",
            user=super_admin_user,
        )

    # Under the lock: the break row and the new row are hashed, not every
    # checkpoint and acknowledgement of the chain.
    assert len(hashed_under_lock) <= 3, len(hashed_under_lock)


def test_acknowledging_an_unknown_fingerprint_is_rejected(facility, staff_user, super_admin_user):
    rows = _rows(facility, staff_user)
    _delete(rows[1])

    with pytest.raises(ValidationError):
        acknowledge_chain_break(
            facility,
            row_id=str(rows[2].pk),
            fingerprint="0" * 64,
            predecessor_hash=rows[0].entry_hash,
            justification="x",
            user=super_admin_user,
        )
    assert not AuditLog.objects.filter(action=AuditLog.Action.AUDIT_CHAIN_BREAK_ACKNOWLEDGED).exists()


def test_acknowledging_a_break_of_another_chain_is_rejected(facility, other_facility, staff_user, super_admin_user):
    _rows(facility, staff_user)
    foreign = _rows(other_facility, None)
    _delete(foreign[1])
    shown = verify_chain(other_facility)
    key = (str(foreign[2].pk), LINKAGE)

    with pytest.raises(ValidationError):
        acknowledge_chain_break(
            facility,
            row_id=key[0],
            fingerprint=shown.fingerprints[key],
            predecessor_hash=shown.predecessors[key],
            justification="x",
            user=super_admin_user,
        )
    assert not AuditLog.objects.filter(action=AuditLog.Action.AUDIT_CHAIN_BREAK_ACKNOWLEDGED).exists()


def test_acknowledging_twice_is_rejected(facility, staff_user, super_admin_user):
    rows = _rows(facility, staff_user)
    _delete(rows[1])
    _acknowledge(facility, rows[2], LINKAGE, super_admin_user)

    with pytest.raises(ValidationError):
        _acknowledge(facility, rows[2], LINKAGE, super_admin_user)
    assert AuditLog.objects.filter(action=AuditLog.Action.AUDIT_CHAIN_BREAK_ACKNOWLEDGED).count() == 1


@pytest.mark.parametrize("justification", ["", "   "])
def test_acknowledging_without_justification_is_rejected(facility, staff_user, super_admin_user, justification):
    rows = _rows(facility, staff_user)
    _delete(rows[1])

    with pytest.raises(ValidationError):
        _acknowledge(facility, rows[2], LINKAGE, super_admin_user, justification=justification)
    assert verify_chain(facility).ok is False


@pytest.mark.parametrize(("length", "accepted"), [(1000, True), (1001, False)])
def test_justification_length_limit(facility, staff_user, super_admin_user, length, accepted):
    rows = _rows(facility, staff_user)
    _delete(rows[1])

    if accepted:
        _acknowledge(facility, rows[2], LINKAGE, super_admin_user, justification="a" * length)
    else:
        with pytest.raises(ValidationError):
            _acknowledge(facility, rows[2], LINKAGE, super_admin_user, justification="a" * length)
    assert verify_chain(facility).ok is accepted


def test_tail_truncation_break_cannot_be_acknowledged(facility, staff_user):
    _rows(facility, staff_user, n=2)
    hwm = HighWaterMarkStore(path="", chains={str(facility.pk): {"count": 3, "last_entry_hash": "f" * 64}})

    result = verify_chain(facility, hwm=hwm)

    assert result.ok is False
    assert [row_id for row_id, _reason in result.breaks] == [None]
    assert result.fingerprints == {}


# ---------------------------------------------------------------------------
# verify_audit_chain (nightly run) and the external anchor
# ---------------------------------------------------------------------------


def test_nightly_run_is_green_and_writes_the_acknowledgement_to_the_anchor(
    facility, staff_user, super_admin_user, settings, tmp_path
):
    settings.AUDIT_HWM_PATH = str(tmp_path / "hwm.json")
    rows = _rows(facility, staff_user)
    _delete(rows[1])
    ack = _acknowledge(facility, rows[2], LINKAGE, super_admin_user)
    assert not (tmp_path / "hwm.json").exists()

    stdout = StringIO()
    call_command("verify_audit_chain", stdout=stdout, stderr=StringIO())

    anchor = json.loads((tmp_path / "hwm.json").read_text())["chains"][str(facility.pk)]
    assert anchor["acknowledged"] == [
        {
            "ack_hash": ack.entry_hash,
            "row_id": str(rows[2].pk),
            "fingerprint": ack.detail["break_fingerprint"],
            "predecessor_hash": ack.detail["predecessor_hash"],
        }
    ]
    assert anchor["last_entry_hash"] == AuditLog.objects.get(pk=ack.pk).entry_hash
    # Only which break is acknowledged, never who, when or why.
    assert set(anchor) == {"count", "last_entry_hash", "last_entry_at", "acknowledged"}
    assert all(
        set(item) == {"ack_hash", "row_id", "fingerprint", "predecessor_hash"} for item in anchor["acknowledged"]
    )
    assert "acknowledged" in stdout.getvalue()
    assert "anerkannt" not in stdout.getvalue()
    assert str(rows[2].pk) in stdout.getvalue()


def test_anchor_keeps_an_acknowledgement_after_its_break_is_gone(
    facility, staff_user, super_admin_user, settings, tmp_path
):
    settings.AUDIT_HWM_PATH = str(tmp_path / "hwm.json")
    rows = _rows(facility, staff_user)
    _delete(rows[1])
    ack = _acknowledge(facility, rows[2], LINKAGE, super_admin_user)
    call_command("verify_audit_chain", stdout=StringIO(), stderr=StringIO())
    other = _rows(facility, staff_user, n=1)[0]
    assert other.pk

    call_command("verify_audit_chain", stdout=StringIO(), stderr=StringIO())

    anchor = json.loads((tmp_path / "hwm.json").read_text())["chains"][str(facility.pk)]
    assert [entry["ack_hash"] for entry in anchor["acknowledged"]] == [ack.entry_hash]


def test_anchor_keeps_one_entry_when_a_restore_gives_the_acknowledgement_another_id(
    facility, staff_user, super_admin_user, settings, tmp_path
):
    import uuid

    settings.AUDIT_HWM_PATH = str(tmp_path / "hwm.json")
    rows = _rows(facility, staff_user)
    _delete(rows[1])
    ack = _acknowledge(facility, rows[2], LINKAGE, super_admin_user)
    call_command("verify_audit_chain", stdout=StringIO(), stderr=StringIO())
    # A restore that recreates the row under another id: the id is not part
    # of the row hash, so the chain stays intact.
    with transaction.atomic(), bypass_replication_triggers():
        AuditLog.objects.filter(pk=ack.pk).update(id=uuid.uuid4())
    assert verify_chain(facility).ok is True

    call_command("verify_audit_chain", stdout=StringIO(), stderr=StringIO())

    anchor = json.loads((tmp_path / "hwm.json").read_text())["chains"][str(facility.pk)]
    assert [item["ack_hash"] for item in anchor["acknowledged"]] == [ack.entry_hash]


def test_nightly_run_fails_when_the_anchor_maps_an_acknowledgement_to_another_break(
    facility, staff_user, super_admin_user, settings, tmp_path
):
    settings.AUDIT_HWM_PATH = str(tmp_path / "hwm.json")
    rows = _rows(facility, staff_user)
    _delete(rows[1])
    _acknowledge(facility, rows[2], LINKAGE, super_admin_user)
    call_command("verify_audit_chain", stdout=StringIO(), stderr=StringIO())
    store = HighWaterMarkStore.load(str(tmp_path / "hwm.json"))
    store.chains[str(facility.pk)]["acknowledged"][0]["fingerprint"] = "0" * 64
    store.save()
    anchored = (tmp_path / "hwm.json").read_bytes()
    stderr = StringIO()

    with pytest.raises(SystemExit) as exc:
        call_command("verify_audit_chain", stdout=StringIO(), stderr=stderr)

    assert exc.value.code == 1
    assert "conflicts with the anchor" in stderr.getvalue()
    assert (tmp_path / "hwm.json").read_bytes() == anchored


def test_anchor_tells_a_grown_gap_from_the_gap_acknowledged_first(
    facility, staff_user, super_admin_user, settings, tmp_path
):
    settings.AUDIT_HWM_PATH = str(tmp_path / "hwm.json")
    rows = _rows(facility, staff_user)
    _delete(rows[2])
    first = _acknowledge(facility, rows[3], LINKAGE, super_admin_user)
    _delete(rows[1])
    second = _acknowledge(facility, rows[3], LINKAGE, super_admin_user, justification="Second restore")

    call_command("verify_audit_chain", stdout=StringIO(), stderr=StringIO())

    anchor = json.loads((tmp_path / "hwm.json").read_text())["chains"][str(facility.pk)]
    assert [(item["row_id"], item["predecessor_hash"]) for item in anchor["acknowledged"]] == [
        (str(rows[3].pk), rows[1].entry_hash),
        (str(rows[3].pk), rows[0].entry_hash),
    ]
    assert [item["predecessor_hash"] for item in anchor["acknowledged"]] == [
        first.detail["predecessor_hash"],
        second.detail["predecessor_hash"],
    ]


@pytest.mark.parametrize("matching_last", [True, False])
def test_nightly_run_fails_on_two_anchor_entries_for_one_row_hash(
    facility, staff_user, super_admin_user, settings, tmp_path, matching_last
):
    settings.AUDIT_HWM_PATH = str(tmp_path / "hwm.json")
    rows = _rows(facility, staff_user)
    _delete(rows[1])
    _acknowledge(facility, rows[2], LINKAGE, super_admin_user)
    call_command("verify_audit_chain", stdout=StringIO(), stderr=StringIO())
    store = HighWaterMarkStore.load(str(tmp_path / "hwm.json"))
    entries = store.chains[str(facility.pk)]["acknowledged"]
    other = dict(entries[0], fingerprint="0" * 64)
    entries[:] = [other, entries[0]] if matching_last else [entries[0], other]
    store.save()
    anchored = (tmp_path / "hwm.json").read_bytes()
    stderr = StringIO()

    with pytest.raises(SystemExit) as exc:
        call_command("verify_audit_chain", stdout=StringIO(), stderr=stderr)

    assert exc.value.code == 1
    assert "conflicts with the anchor" in stderr.getvalue()
    assert (tmp_path / "hwm.json").read_bytes() == anchored


def test_nightly_run_fails_on_two_anchor_entries_for_an_expired_row_hash(facility, staff_user, settings, tmp_path):
    settings.AUDIT_HWM_PATH = str(tmp_path / "hwm.json")
    _rows(facility, staff_user, n=3)
    call_command("verify_audit_chain", stdout=StringIO(), stderr=StringIO())
    store = HighWaterMarkStore.load(str(tmp_path / "hwm.json"))
    entry = {"ack_hash": "a" * 64, "row_id": "r", "fingerprint": "0" * 64, "predecessor_hash": ""}
    store.chains[str(facility.pk)]["acknowledged"] = [entry, dict(entry, fingerprint="1" * 64)]
    store.save()
    stderr = StringIO()

    with pytest.raises(SystemExit):
        call_command("verify_audit_chain", stdout=StringIO(), stderr=stderr)

    assert "conflicts with the anchor" in stderr.getvalue()


def test_nightly_run_without_an_anchor_says_nothing_is_anchored(facility, staff_user, super_admin_user, settings):
    settings.AUDIT_HWM_PATH = ""
    rows = _rows(facility, staff_user)
    _delete(rows[1])
    _acknowledge(facility, rows[2], LINKAGE, super_admin_user)
    stdout = StringIO()

    call_command("verify_audit_chain", stdout=stdout, stderr=StringIO())

    assert "no external anchor configured" in stdout.getvalue()


def test_nightly_run_with_a_further_break_fails_and_leaves_the_anchor(
    facility, staff_user, super_admin_user, settings, tmp_path
):
    settings.AUDIT_HWM_PATH = str(tmp_path / "hwm.json")
    rows = _rows(facility, staff_user)
    _delete(rows[1])
    _acknowledge(facility, rows[2], LINKAGE, super_admin_user)
    _edit(rows[4])

    stderr = StringIO()
    with pytest.raises(SystemExit) as exc:
        call_command("verify_audit_chain", stdout=StringIO(), stderr=stderr)

    assert exc.value.code == 1
    assert str(rows[4].pk) in stderr.getvalue()
    assert not (tmp_path / "hwm.json").exists()
    assert not AuditLog.objects.filter(action=AuditLog.Action.AUDIT_CHAIN_VERIFIED).exists()


_CORE = Path(__file__).resolve().parents[1] / "core"
# Modules that may write the external anchor, none of them served by the web
# process: the nightly check and the seed flush (both management commands).
_ANCHOR_WRITERS = {
    "management/commands/verify_audit_chain.py": "nightly check, the only regular writer",
    "seed/flush.py": "resets the anchor together with the seeded data (seed command only)",
    "services/audit/hwm.py": "the store itself",
}
_WRITE_METHODS = {"save", "record", "retire", "reactivate"}


def _anchor_writes(path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    imports_store = any(
        isinstance(node, ast.ImportFrom) and node.module == "core.services.audit.hwm" for node in ast.walk(tree)
    )
    if not imports_store:
        return []
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Attribute) and func.attr in _WRITE_METHODS:
            found.append(f"{func.attr}() at line {node.lineno}")
        if isinstance(func, ast.Name) and func.id == "HighWaterMarkStore":
            found.append(f"HighWaterMarkStore() at line {node.lineno}")
    return found


def test_only_offline_commands_write_the_external_anchor():
    """The web process keeps read access to the anchor only (Refs #3035)."""
    offenders = {}
    for path in sorted(_CORE.rglob("*.py")):
        relative = path.relative_to(_CORE).as_posix()
        if relative in _ANCHOR_WRITERS:
            continue
        writes = _anchor_writes(path)
        if writes:
            offenders[relative] = writes
    assert offenders == {}
    assert _anchor_writes(_CORE / "views/system/audit_chain.py") == []
    assert _anchor_writes(_CORE / "management/commands/verify_audit_chain.py")


def test_anchor_write_detector_flags_a_write(tmp_path):
    module = tmp_path / "web.py"
    module.write_text("from core.services.audit.hwm import HighWaterMarkStore\nstore.record(1, 2, 'h')\n")

    assert _anchor_writes(module) == ["record() at line 2"]


# ---------------------------------------------------------------------------
# Pruning past an acknowledged break
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
class TestPruneWithAcknowledgedBreak:
    def setup_method(self):
        if connection.vendor != "postgresql":
            pytest.skip("prune_auditlog needs PostgreSQL.")

    def _old(self, facility, days_ago, now, action=AuditLog.Action.LOGIN):
        return AuditLog.objects.create(facility=facility, action=action, timestamp=now - timedelta(days=days_ago))

    def _chain(self, facility, now, ages, exempt=()):
        rows = [
            self._old(facility, age, now, AuditLog.Action.SECURITY_VIOLATION if i in exempt else AuditLog.Action.LOGIN)
            for i, age in enumerate(ages)
        ]
        for row in rows:
            row.refresh_from_db()
        return rows

    def test_unacknowledged_break_blocks_the_prune(self, facility, settings_obj):
        settings_obj.auditlog_retention_months = 12
        settings_obj.save()
        now = timezone.now()
        rows = self._chain(facility, now, [500, 499, 498, 2])
        _delete(rows[1])

        result = prune_auditlog(facility, settings_obj, now=now)

        assert result["count"] == 0
        assert result["integrity_break"] == str(rows[2].pk)

    def test_prune_removes_an_expired_acknowledged_break(self, facility, settings_obj, super_admin_user):
        settings_obj.auditlog_retention_months = 12
        settings_obj.save()
        now = timezone.now()
        rows = self._chain(facility, now, [500, 499, 498, 2])
        _delete(rows[1])
        _acknowledge(facility, rows[2], LINKAGE, super_admin_user)

        result = prune_auditlog(facility, settings_obj, now=now)

        assert result == {"count": 2}
        assert not AuditLog.objects.filter(pk__in=[rows[0].pk, rows[2].pk]).exists()
        assert AuditLog.objects.filter(pk=rows[3].pk).exists()
        assert verify_chain(facility).ok is True

    def test_prune_of_the_predecessor_keeps_the_acknowledged_break_covered(
        self, facility, settings_obj, super_admin_user
    ):
        settings_obj.auditlog_retention_months = 12
        settings_obj.save()
        now = timezone.now()
        rows = self._chain(facility, now, [500, 499, 10, 2])
        _delete(rows[1])
        _acknowledge(facility, rows[2], LINKAGE, super_admin_user)

        result = prune_auditlog(facility, settings_obj, now=now)

        assert result == {"count": 1}
        assert not AuditLog.objects.filter(pk=rows[0].pk).exists()
        assert AuditLog.objects.filter(pk=rows[2].pk).exists()
        result = verify_chain(facility)
        assert result.ok is True, result.breaks
        assert [item.row_id for item in result.acknowledged] == [str(rows[2].pk)]

    def test_pruned_predecessor_of_a_surviving_break_is_recorded_as_boundary(
        self, facility, settings_obj, super_admin_user
    ):
        # The break row is prune-exempt; a newer row is pruned too, so the
        # predecessor is not the newest pruned row of the run.
        settings_obj.auditlog_retention_months = 12
        settings_obj.save()
        now = timezone.now()
        rows = self._chain(facility, now, [500, 499, 498, 497, 2], exempt=(2,))
        _delete(rows[1])
        _acknowledge(facility, rows[2], LINKAGE, super_admin_user)

        result = prune_auditlog(facility, settings_obj, now=now)

        assert result == {"count": 2}
        checkpoint = AuditLog.objects.get(facility=facility, action=AuditLog.Action.AUDIT_PRUNE_CHECKPOINT)
        assert rows[0].entry_hash in checkpoint.detail["boundary_hashes"]
        assert checkpoint.detail["boundary_hash"] == rows[3].entry_hash
        result = verify_chain(facility)
        assert result.ok is True, result.breaks
        assert [item.row_id for item in result.acknowledged] == [str(rows[2].pk)]

    def test_nightly_order_prune_then_check_anchors_the_acknowledgement(
        self, facility, settings_obj, super_admin_user, settings, tmp_path
    ):
        # Crontab order: enforce_retention (03:00) prunes the acknowledged,
        # expired break row before verify_audit_chain (03:30) runs.
        settings.AUDIT_HWM_PATH = str(tmp_path / "hwm.json")
        settings_obj.auditlog_retention_months = 12
        settings_obj.save()
        now = timezone.now()
        rows = self._chain(facility, now, [500, 499, 498, 2])
        _delete(rows[1])
        ack = _acknowledge(facility, rows[2], LINKAGE, super_admin_user)

        assert prune_auditlog(facility, settings_obj, now=now) == {"count": 2}
        call_command("verify_audit_chain", stdout=StringIO(), stderr=StringIO())

        entry = json.loads((tmp_path / "hwm.json").read_text())["chains"][str(facility.pk)]
        assert entry["acknowledged"] == [
            {
                "ack_hash": ack.entry_hash,
                "row_id": str(rows[2].pk),
                "fingerprint": ack.detail["break_fingerprint"],
                "predecessor_hash": ack.detail["predecessor_hash"],
            }
        ]

    def test_a_further_break_still_blocks_the_prune(self, facility, settings_obj, super_admin_user):
        settings_obj.auditlog_retention_months = 12
        settings_obj.save()
        now = timezone.now()
        rows = self._chain(facility, now, [500, 499, 498, 497, 2])
        _delete(rows[1])
        _acknowledge(facility, rows[2], LINKAGE, super_admin_user)
        _edit(rows[3])

        result = prune_auditlog(facility, settings_obj, now=now)

        assert result["count"] == 0
        assert result["integrity_break"] == str(rows[3].pk)
        assert AuditLog.objects.filter(pk=rows[0].pk).exists()

    def test_confirmation_gives_up_when_the_chain_stays_locked(self, facility, super_admin_user, monkeypatch):
        import threading

        from django.db import connections

        from core.services.audit import acknowledgement as ack_mod
        from core.services.audit.chain import advisory_lock_name

        rows = self._chain(facility, timezone.now(), [5, 4, 3])
        _delete(rows[1])
        shown = verify_chain(facility)
        key = (str(rows[2].pk), LINKAGE)
        monkeypatch.setattr(ack_mod, "LOCK_TIMEOUT", "200ms")
        locked = threading.Event()
        release = threading.Event()

        def hold_chain_lock():
            try:
                with transaction.atomic(), connection.cursor() as cur:
                    cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", [advisory_lock_name(facility.pk)])
                    locked.set()
                    release.wait(timeout=15)
            finally:
                connections.close_all()

        holder = threading.Thread(target=hold_chain_lock)
        holder.start()
        try:
            assert locked.wait(timeout=10)
            with pytest.raises(ValidationError) as exc:
                acknowledge_chain_break(
                    facility,
                    row_id=key[0],
                    fingerprint=shown.fingerprints[key],
                    predecessor_hash=shown.predecessors[key],
                    justification="Restore",
                    user=super_admin_user,
                )
        finally:
            release.set()
            holder.join(timeout=30)

        assert exc.value.code == "busy"
        assert not AuditLog.objects.filter(action=AuditLog.Action.AUDIT_CHAIN_BREAK_ACKNOWLEDGED).exists()

    def test_prune_does_not_take_an_acknowledged_hash_mismatch_as_a_boundary(
        self, facility, settings_obj, super_admin_user
    ):
        settings_obj.auditlog_retention_months = 12
        settings_obj.save()
        now = timezone.now()
        rows = self._chain(facility, now, [500, 499, 2, 1])
        _copy_hash(rows[1], rows[0])
        _acknowledge(facility, rows[0], MISMATCH, super_admin_user)

        result = prune_auditlog(facility, settings_obj, now=now)

        assert result["count"] == 0
        assert result["integrity_break"] == str(rows[2].pk)
        assert AuditLog.objects.filter(pk=rows[0].pk).exists()

    def test_deadlock_with_the_former_anonymisation_lock_order_reports_busy(self, facility, super_admin_user):
        """A writer that takes the audit table before the chain lock meets the
        acknowledgement in a deadlock; the acknowledgement answers ``busy``.

        Simulated with the lock order the person anonymisation had before
        #3258 (trigger bypass over all tables, then its audit row). The
        anonymisation now opens only the history table; the test keeps the
        reverse order to pin the busy answer for any such writer.
        """
        import threading
        import time

        from django.db import OperationalError, connections

        rows = self._chain(facility, timezone.now(), [5, 4, 3, 2])
        _delete(rows[1])
        shown = verify_chain(facility)
        key = (str(rows[2].pk), LINKAGE)
        table_locked = threading.Event()
        outcome = {}

        def anonymisation():
            # Former lock order of the person anonymisation (before #3258):
            # the trigger bypass over all tables (SHARE ROW EXCLUSIVE on the
            # audit table), then its audit row (chain lock).
            try:
                with transaction.atomic():
                    with bypass_replication_triggers():
                        pass
                    table_locked.set()
                    time.sleep(0.3)
                    audit_event(AuditLog.Action.LOGIN, user=None, facility=facility)
                outcome["anonymisation"] = "ok"
            except OperationalError as exc:
                outcome["anonymisation"] = getattr(exc.__cause__, "sqlstate", None)
            finally:
                connections.close_all()

        thread = threading.Thread(target=anonymisation)
        thread.start()
        try:
            assert table_locked.wait(timeout=10)
            with pytest.raises(ValidationError) as exc:
                acknowledge_chain_break(
                    facility,
                    row_id=key[0],
                    fingerprint=shown.fingerprints[key],
                    predecessor_hash=shown.predecessors[key],
                    justification="Restore",
                    user=super_admin_user,
                )
        finally:
            thread.join(timeout=30)

        assert exc.value.code == "busy"
        assert outcome["anonymisation"] == "ok"
        assert not AuditLog.objects.filter(action=AuditLog.Action.AUDIT_CHAIN_BREAK_ACKNOWLEDGED).exists()

    def test_two_concurrent_confirmations_write_one_acknowledgement(self, facility, super_admin_user, monkeypatch):
        import threading

        from django.db import connections

        from core.services.audit import acknowledgement as ack_mod

        rows = self._chain(facility, timezone.now(), [5, 4, 3])
        _delete(rows[1])
        shown = verify_chain(facility)
        key = (str(rows[2].pk), LINKAGE)
        barrier = threading.Barrier(2, timeout=3)
        original = ack_mod.verify_chain

        def verify_then_wait(*args, **kwargs):
            result = original(*args, **kwargs)
            try:
                barrier.wait()  # both confirmations have read the open break
            except threading.BrokenBarrierError:
                pass
            return result

        monkeypatch.setattr(ack_mod, "verify_chain", verify_then_wait)
        outcomes = []

        def confirm():
            try:
                acknowledge_chain_break(
                    facility,
                    row_id=key[0],
                    fingerprint=shown.fingerprints[key],
                    predecessor_hash=shown.predecessors[key],
                    justification="Restore",
                    user=super_admin_user,
                )
                outcomes.append("written")
            except ValidationError:
                outcomes.append("rejected")
            finally:
                connections.close_all()

        threads = [threading.Thread(target=confirm) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)

        assert sorted(outcomes) == ["rejected", "written"]
        assert AuditLog.objects.filter(action=AuditLog.Action.AUDIT_CHAIN_BREAK_ACKNOWLEDGED).count() == 1

    def test_anchor_keeps_an_acknowledgement_whose_break_row_was_pruned(
        self, facility, settings_obj, super_admin_user, settings, tmp_path
    ):
        # Refs #3255: the break row follows the regular period, the
        # acknowledgement is kept; the anchor entry stays as it was.
        settings.AUDIT_HWM_PATH = str(tmp_path / "hwm.json")
        settings_obj.auditlog_retention_months = 12
        settings_obj.save()
        now = timezone.now()
        rows = self._chain(facility, now, [800, 799, 798])
        _delete(rows[1])
        ack = _acknowledge(facility, rows[2], LINKAGE, super_admin_user)
        call_command("verify_audit_chain", stdout=StringIO(), stderr=StringIO())

        prune_auditlog(facility, settings_obj, now=now + timedelta(days=400))
        assert not AuditLog.objects.filter(pk__in=[rows[0].pk, rows[2].pk]).exists()
        assert AuditLog.objects.get(pk=ack.pk).entry_hash == ack.entry_hash
        call_command("verify_audit_chain", stdout=StringIO(), stderr=StringIO())

        entry = json.loads((tmp_path / "hwm.json").read_text())["chains"][str(facility.pk)]
        assert [item["ack_hash"] for item in entry["acknowledged"]] == [ack.entry_hash]
        after = verify_chain(facility)
        assert after.ok is True, after.breaks
        assert after.acknowledged == []

    def test_anchored_acknowledgement_keeps_covering_its_break_after_the_audit_period(
        self, facility, settings_obj, super_admin_user, settings, tmp_path
    ):
        # Refs #3255: the acknowledgement outlives the regular period, so the
        # nightly check with the external anchor stays green.
        settings.AUDIT_HWM_PATH = str(tmp_path / "hwm.json")
        settings_obj.auditlog_retention_months = 12
        settings_obj.save()
        now = timezone.now()
        rows = self._chain(facility, now, [500, 499, 498, 2], exempt=(2,))
        _delete(rows[1])
        ack = _acknowledge(facility, rows[2], LINKAGE, super_admin_user)
        call_command("verify_audit_chain", stdout=StringIO(), stderr=StringIO())
        anchored = json.loads((tmp_path / "hwm.json").read_text())["chains"][str(facility.pk)]
        assert anchored["acknowledged"][0]["ack_hash"] == ack.entry_hash

        assert prune_auditlog(facility, settings_obj, now=now + timedelta(days=5000)) == {"count": 2}
        call_command("verify_audit_chain", stdout=StringIO(), stderr=StringIO())

        entry = json.loads((tmp_path / "hwm.json").read_text())["chains"][str(facility.pk)]
        assert entry["acknowledged"] == anchored["acknowledged"]
        checkpoint = AuditLog.objects.get(facility=facility, action=AuditLog.Action.AUDIT_PRUNE_CHECKPOINT)
        assert entry["last_entry_hash"] != anchored["last_entry_hash"]
        assert entry["last_entry_hash"] == checkpoint.entry_hash
        after = verify_chain(facility)
        assert after.ok is True, after.breaks
        assert [(item.row_id, item.ack_id) for item in after.acknowledged] == [(str(rows[2].pk), str(ack.pk))]

    def test_acknowledgement_outlives_the_audit_period_and_keeps_its_break_acknowledged(
        self, facility, settings_obj, super_admin_user
    ):
        # Refs #3255: the break row is prune-exempt, the acknowledgement is
        # kept as well. Regular rows on both sides of it still expire.
        settings_obj.auditlog_retention_months = 12
        settings_obj.save()
        now = timezone.now()
        rows = self._chain(facility, now, [500, 499, 498, 2], exempt=(2,))
        _delete(rows[1])
        ack = _acknowledge(facility, rows[2], LINKAGE, super_admin_user)
        neighbour = audit_event(AuditLog.Action.LOGIN, user=None, facility=facility)
        assert ack.prev_hash == rows[3].entry_hash
        assert neighbour.prev_hash == ack.entry_hash

        result = prune_auditlog(facility, settings_obj, now=now + timedelta(days=5000))

        assert result == {"count": 3}
        assert not AuditLog.objects.filter(pk__in=[rows[0].pk, rows[3].pk, neighbour.pk]).exists()
        kept = AuditLog.objects.get(pk=ack.pk)
        assert (kept.entry_hash, kept.prev_hash, kept.timestamp, kept.detail) == (
            ack.entry_hash,
            ack.prev_hash,
            ack.timestamp,
            ack.detail,
        )
        assert list(
            AuditLog.objects.filter(action=AuditLog.Action.AUDIT_CHAIN_BREAK_ACKNOWLEDGED).values_list("pk", flat=True)
        ) == [ack.pk]
        assert AuditLog.objects.filter(pk=rows[2].pk).exists()
        checkpoint = AuditLog.objects.get(facility=facility, action=AuditLog.Action.AUDIT_PRUNE_CHECKPOINT)
        assert rows[3].entry_hash in checkpoint.detail["boundary_hashes"]
        assert checkpoint.detail["boundary_hash"] == neighbour.entry_hash
        after = verify_chain(facility)
        assert after.ok is True, after.breaks
        assert after.breaks == []
        assert [(item.row_id, item.reason, item.ack_id) for item in after.acknowledged] == [
            (str(rows[2].pk), LINKAGE, str(ack.pk))
        ]

    def test_kept_acknowledgement_does_not_cover_a_further_break(self, facility, settings_obj, super_admin_user):
        settings_obj.auditlog_retention_months = 12
        settings_obj.save()
        now = timezone.now()
        rows = self._chain(facility, now, [500, 499, 498, 2], exempt=(2,))
        _delete(rows[1])
        ack = _acknowledge(facility, rows[2], LINKAGE, super_admin_user)
        assert prune_auditlog(facility, settings_obj, now=now + timedelta(days=5000)) == {"count": 2}
        later = audit_event(AuditLog.Action.CLIENT_UPDATE, user=None, facility=facility, detail={"count": 1})
        _edit(later)

        after = verify_chain(facility)

        assert AuditLog.objects.filter(pk=ack.pk).exists()
        assert after.ok is False
        assert after.breaks == [(str(later.pk), MISMATCH)]
        assert [item.row_id for item in after.acknowledged] == [str(rows[2].pk)]

    @pytest.mark.parametrize("same_chain", [True, False])
    def test_further_break_keeps_the_nightly_check_and_the_anchor_red_after_the_audit_period(
        self, facility, settings_obj, super_admin_user, settings, tmp_path, same_chain
    ):
        # Refs #3255: the kept acknowledgement covers neither another break of
        # its own chain nor one in another chain; the anchor is not moved on.
        settings.AUDIT_HWM_PATH = str(tmp_path / "hwm.json")
        settings_obj.auditlog_retention_months = 12
        settings_obj.save()
        now = timezone.now()
        rows = self._chain(facility, now, [500, 499, 498, 2], exempt=(2,))
        _delete(rows[1])
        ack = _acknowledge(facility, rows[2], LINKAGE, super_admin_user)
        # The preview counts the same rows as the prune, without the acknowledgement.
        later = now + timedelta(days=5000)
        assert prune_auditlog(facility, settings_obj, now=later, dry_run=True) == {"count": 2}
        assert prune_auditlog(facility, settings_obj, now=later) == {"count": 2}
        # A further run finds nothing but exempt rows and leaves the chain alone.
        assert prune_auditlog(facility, settings_obj, now=later) == {"count": 0}
        call_command("verify_audit_chain", stdout=StringIO(), stderr=StringIO())
        anchored = (tmp_path / "hwm.json").read_bytes()

        chain = facility if same_chain else None
        broken = audit_event(AuditLog.Action.CLIENT_UPDATE, user=None, facility=chain, detail={"count": 1})
        _edit(broken)
        with pytest.raises(SystemExit) as exc:
            call_command("verify_audit_chain", stdout=StringIO(), stderr=StringIO())

        assert exc.value.code == 1
        assert (tmp_path / "hwm.json").read_bytes() == anchored
        assert verify_chain(chain).breaks == [(str(broken.pk), MISMATCH)]
        assert [item.ack_id for item in verify_chain(facility).acknowledged] == [str(ack.pk)]

    def test_tampered_acknowledgement_still_covers_nothing_after_the_audit_period(
        self, facility, settings_obj, super_admin_user
    ):
        settings_obj.auditlog_retention_months = 12
        settings_obj.save()
        now = timezone.now()
        rows = self._chain(facility, now, [500, 499, 498, 2], exempt=(2,))
        _delete(rows[1])
        ack = _acknowledge(facility, rows[2], LINKAGE, super_admin_user)
        with transaction.atomic(), bypass_replication_triggers():
            AuditLog.objects.filter(pk=ack.pk).update(detail={**ack.detail, "justification": "changed"})

        result = prune_auditlog(facility, settings_obj, now=now + timedelta(days=5000))

        assert result["count"] == 0
        assert result["integrity_break"] == str(rows[2].pk)
        assert AuditLog.objects.filter(pk__in=[rows[0].pk, rows[3].pk, ack.pk]).count() == 3
        after = verify_chain(facility)
        assert after.ok is False
        assert (str(rows[2].pk), LINKAGE) in after.breaks
        assert (str(ack.pk), MISMATCH) in after.breaks
        assert after.acknowledged == []

    def test_system_chain_acknowledgement_outlives_the_installation_period(
        self, facility, settings_obj, super_admin_user, settings
    ):
        # Refs #3255: the facility-less chain keeps its acknowledgement too;
        # it covers nothing in a facility chain.
        from core.retention.audit_pruning import prune_system_auditlog

        settings.AUDITLOG_SYSTEM_RETENTION_MONTHS = 12
        settings_obj.auditlog_retention_months = 12
        settings_obj.save()
        now = timezone.now()
        rows = self._chain(None, now, [500, 499, 498, 2], exempt=(2,))
        _delete(rows[1])
        ack = _acknowledge(None, rows[2], LINKAGE, super_admin_user)
        foreign = self._chain(facility, now, [500, 499, 498, 2], exempt=(2,))
        _delete(foreign[1])

        assert prune_system_auditlog(now=now + timedelta(days=5000)) == {"count": 2}
        foreign_result = prune_auditlog(facility, settings_obj, now=now + timedelta(days=5000))

        assert not AuditLog.objects.filter(pk__in=[rows[0].pk, rows[3].pk]).exists()
        kept = AuditLog.objects.get(pk=ack.pk)
        assert (kept.facility_id, kept.entry_hash) == (None, ack.entry_hash)
        after = verify_chain(None)
        assert after.ok is True, after.breaks
        assert [(item.row_id, item.ack_id) for item in after.acknowledged] == [(str(rows[2].pk), str(ack.pk))]
        assert foreign_result == {"count": 0, "integrity_break": str(foreign[2].pk)}
        assert AuditLog.objects.filter(pk__in=[foreign[0].pk, foreign[3].pk]).count() == 2
        foreign_after = verify_chain(facility)
        assert foreign_after.ok is False
        assert foreign_after.breaks == [(str(foreign[2].pk), LINKAGE)]
        assert foreign_after.acknowledged == []
