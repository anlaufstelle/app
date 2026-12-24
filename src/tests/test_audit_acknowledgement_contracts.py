"""Revalidation and failure modes when confirming audit chain breaks (Refs #3035)."""

import pytest
from django.core.exceptions import ValidationError
from django.db import OperationalError, connection
from psycopg import errors

from core.models import AuditLog
from core.services.audit import audit_event
from core.services.audit.acknowledgement import _changed_since_check, acknowledge_chain_break, clean_justification
from core.services.audit.chain import BREAK_LINKAGE, advisory_lock_name, verify_chain
from tests.test_audit_chain_acknowledgement import LINKAGE, _acknowledge, _delete, _rows


@pytest.mark.parametrize("blank", [None, " \t\n"])
def test_missing_justification_has_a_required_error_and_a_message(blank):
    with pytest.raises(ValidationError) as exc:
        clean_justification(blank)
    assert exc.value.code == "justification_required"
    assert exc.value.message


def test_justification_limit_counts_trimmed_characters_and_reports_the_limit():
    at_limit = "ä" * 1000
    assert clean_justification(f"  {at_limit}\n") == at_limit
    with pytest.raises(ValidationError) as exc:
        clean_justification(at_limit + "x")
    assert exc.value.code == "justification_too_long"
    assert "1000" in exc.value.message


@pytest.mark.django_db
def test_unrecognised_fingerprint_takes_precedence_over_a_changed_predecessor(facility, staff_user, super_admin_user):
    rows = _rows(facility, staff_user)
    _delete(rows[2])
    shown = verify_chain(facility)
    key = (str(rows[3].pk), LINKAGE)

    fingerprint = shown.fingerprints[key]
    wrong_first_digit = "0" if fingerprint[0] != "0" else "1"
    with pytest.raises(ValidationError) as exc:
        acknowledge_chain_break(
            facility,
            row_id=key[0],
            fingerprint=wrong_first_digit + fingerprint[1:],
            predecessor_hash=rows[0].entry_hash,
            justification="Restore",
            user=super_admin_user,
        )
    assert exc.value.code == "not_open"
    assert exc.value.message
    assert not AuditLog.objects.filter(action=AuditLog.Action.AUDIT_CHAIN_BREAK_ACKNOWLEDGED).exists()


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("cause", "busy"),
    [
        (errors.DeadlockDetected(), True),
        (errors.LockNotAvailable(), True),
        (errors.SerializationFailure(), False),
        (None, False),
    ],
    ids=["deadlock", "lock-timeout", "other-sqlstate", "unclassified"],
)
def test_only_lock_contention_is_reported_as_busy(facility, staff_user, super_admin_user, cause, busy):
    if connection.vendor != "postgresql":
        pytest.skip("Only PostgreSQL takes the advisory lock")
    rows = _rows(facility, staff_user)
    _delete(rows[2])
    failure = OperationalError()

    def fail_at_lock(execute, sql, params, many, context):
        if "pg_advisory_xact_lock" in sql:
            assert params[0] == advisory_lock_name(facility.pk)
            raise failure from cause
        return execute(sql, params, many, context)

    expected = ValidationError if busy else OperationalError
    with connection.execute_wrapper(fail_at_lock), pytest.raises(expected) as exc:
        _acknowledge(facility, rows[3], LINKAGE, super_admin_user)
    if busy:
        assert exc.value.code == "busy"
        assert exc.value.message
        assert exc.value.__cause__ is failure
    else:
        assert exc.value is failure
    assert not AuditLog.objects.filter(action=AuditLog.Action.AUDIT_CHAIN_BREAK_ACKNOWLEDGED).exists()


def _recheck(facility, shown, key):
    return _changed_since_check(facility.pk, key[0], BREAK_LINKAGE, shown.fingerprints[key], shown.predecessors[key])


@pytest.mark.django_db
@pytest.mark.parametrize("boundary_field", ["boundary_hash", "boundary_hashes"])
def test_recheck_recognises_a_new_checkpoint_in_either_format(facility, staff_user, boundary_field):
    rows = _rows(facility, staff_user)
    _delete(rows[2])
    shown = verify_chain(facility)
    key = (str(rows[3].pk), LINKAGE)

    assert _recheck(facility, shown, key) is None
    boundary = rows[2].entry_hash
    audit_event(
        AuditLog.Action.AUDIT_PRUNE_CHECKPOINT,
        user=None,
        facility=facility,
        detail={"pruned_count": 1, boundary_field: boundary if boundary_field == "boundary_hash" else [boundary]},
    )
    assert verify_chain(facility).ok
    assert _recheck(facility, shown, key) == "not_open"


@pytest.mark.django_db
def test_recheck_respects_an_acknowledgement_only_if_its_missing_predecessor_was_pruned(
    facility, staff_user, super_admin_user
):
    rows = _rows(facility, staff_user)
    _delete(rows[2])
    _acknowledge(facility, rows[3], LINKAGE, super_admin_user)
    _delete(rows[1])
    grown = verify_chain(facility)
    key = (str(rows[3].pk), LINKAGE)

    assert _recheck(facility, grown, key) is None
    audit_event(
        AuditLog.Action.AUDIT_PRUNE_CHECKPOINT,
        user=None,
        facility=facility,
        detail={"pruned_count": 1, "boundary_hashes": [rows[1].entry_hash]},
    )
    assert verify_chain(facility).ok
    assert _recheck(facility, grown, key) == "not_open"
