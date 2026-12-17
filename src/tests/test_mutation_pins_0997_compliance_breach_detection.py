"""System login detection, account locks and audit metadata contracts.

Source: mutation delta of the release-0.99.7 checkpoint, 15 mutants.
Groups: eligible failure rows (4), immediate account scope and locks (4),
system finding identity (1), alarm metadata (3), silent immediate alarm (2),
empty burst result (1). Public detector/recorder APIs use real audit rows.
SQL observation checks the account lock's scope without query-count budgets.
"""

from datetime import timedelta
from unittest.mock import patch

import pytest
from django.db import connection
from django.utils import timezone

from core.models import AuditLog, User
from core.services.compliance import breach_detection
from core.services.security.login_lockout import LOCKOUT_THRESHOLD, LOCKOUT_WINDOW

pytestmark = pytest.mark.django_db


def _failures(user, count, *, facility=None, timestamp=None):
    for _ in range(count):
        AuditLog.objects.create(
            action=AuditLog.Action.LOGIN_FAILED,
            user=user,
            facility=facility,
            timestamp=timestamp or timezone.now(),
        )


def _alarms():
    return AuditLog.objects.filter(action=AuditLog.Action.SECURITY_VIOLATION)


@pytest.mark.parametrize("excluded", ["old", "assigned-staff", "other-role"])
def test_system_scan_excludes_ineligible_failures(super_admin_user, facility, excluded):
    """Only recent failures of current system admins count.

    x_detect_super_admin_login_bursts__mutmut_10,
    x_detect_super_admin_login_bursts__mutmut_7,
    x_detect_super_admin_login_bursts__mutmut_8,
    x_detect_super_admin_login_bursts__mutmut_9.
    Mutant numbers stem from the 0.99.7 delta; the detector changed in #3316
    and the numbers are re-mapped by the next central mutation run.
    """
    # Leave fixture audit rows behind the replayed timeline; append old rows first.
    now = timezone.now() + LOCKOUT_WINDOW + timedelta(minutes=5)
    if excluded == "old":
        _failures(super_admin_user, 1, timestamp=now - LOCKOUT_WINDOW - timedelta(seconds=1))
        _failures(super_admin_user, LOCKOUT_THRESHOLD - 1, timestamp=now)
    else:
        user = User.objects.create_user(
            username="excluded-alarm-account",
            role=User.Role.STAFF,
            facility=facility if excluded == "assigned-staff" else None,
        )
        _failures(user, LOCKOUT_THRESHOLD, timestamp=now)

    with patch.object(breach_detection.timezone, "now", return_value=now):
        assert breach_detection.detect_super_admin_login_bursts() == []


def test_system_scan_counts_failures_in_a_facility_chain(super_admin_user, facility):
    """A system admin's failure in a facility chain counts towards the alarm.

    Changed requirement (Refs #3316): the 0.99.7 pin excluded such a row
    ("facility-event"). The account's current role decides now, as for the
    other sign-in heuristics, so rows written before a deploy or a promotion
    reach the threshold.
    """
    now = timezone.now() + LOCKOUT_WINDOW + timedelta(minutes=5)
    _failures(super_admin_user, 1, facility=facility, timestamp=now)
    _failures(super_admin_user, LOCKOUT_THRESHOLD - 1, timestamp=now)

    with patch.object(breach_detection.timezone, "now", return_value=now):
        (finding,) = breach_detection.detect_super_admin_login_bursts()
    assert (finding["kind"], finding["user_id"], finding["count"]) == (
        "super_admin_bruteforce",
        super_admin_user.pk,
        LOCKOUT_THRESHOLD,
    )


def test_immediate_alarm_rejects_a_facility_less_non_admin():
    """A facility-less non-admin gets no alarm result or account row lock.

    x_record_super_admin_login_alarm__mutmut_1.
    """
    user = User.objects.create_user(username="non-system-alarm-account", role=User.Role.STAFF)
    locks = []

    def observe(execute, sql, params, many, context):
        if '"core_user"' in sql and "FOR " in sql:
            locks.append(sql)
        return execute(sql, params, many, context)

    with connection.execute_wrapper(observe):
        assert breach_detection.record_super_admin_login_alarm(user) is None
    assert locks == []


@pytest.mark.postgres
def test_immediate_alarm_locks_only_the_requested_account():
    """The row lock targets the requested ID even when another account sorts first.

    x_record_super_admin_login_alarm__mutmut_6.
    """
    other = User.objects.create_user(username="first-alarm-account", role=User.Role.SUPER_ADMIN)
    target = User.objects.create_user(username="second-alarm-account", role=User.Role.SUPER_ADMIN)
    assert User.objects.filter(facility=None).order_by("pk").first() == other
    locks = []

    def observe(execute, sql, params, many, context):
        if '"core_user"' in sql and ("FOR UPDATE" in sql or "FOR NO KEY UPDATE" in sql):
            locks.append((sql, params))
        return execute(sql, params, many, context)

    with connection.execute_wrapper(observe):
        assert breach_detection.record_super_admin_login_alarm(target) == 0
    assert locks
    for sql, params in locks:
        assert '"core_user"."id" = %s' in sql
        assert '"core_user"."role" = %s' in sql
        assert User.Role.SUPER_ADMIN in params
        assert target.pk in params
        assert other.pk not in params


def test_assignment_does_not_interrupt_the_account_burst(super_admin_user, facility):
    _failures(super_admin_user, LOCKOUT_THRESHOLD)
    User.objects.filter(pk=super_admin_user.pk).update(facility=facility)
    assert super_admin_user.facility_id is None

    assert breach_detection.record_super_admin_login_alarm(super_admin_user) == LOCKOUT_THRESHOLD
    assert _alarms().get(facility=None).user_id == super_admin_user.pk


def test_immediate_alarm_rechecks_role_on_the_stored_account(super_admin_user):
    """A stale admin instance cannot alarm after its stored account loses the role.

    x_record_super_admin_login_alarm__mutmut_7.
    """
    _failures(super_admin_user, LOCKOUT_THRESHOLD)
    User.objects.filter(pk=super_admin_user.pk).update(role=User.Role.STAFF)
    assert super_admin_user.is_super_admin

    assert breach_detection.record_super_admin_login_alarm(super_admin_user) is None
    assert not _alarms().exists()


def test_immediate_alarm_does_not_scan_another_accounts_burst(super_admin_user):
    """A different account's burst neither creates an alarm nor changes this return value.

    x_record_super_admin_login_alarm__mutmut_12,
    x_record_super_admin_login_alarm__mutmut_21.
    """
    other = User.objects.create_user(username="other-burst-account", role=User.Role.SUPER_ADMIN)
    _failures(other, LOCKOUT_THRESHOLD)
    _failures(super_admin_user, LOCKOUT_THRESHOLD - 1)

    assert breach_detection.record_super_admin_login_alarm(super_admin_user) == 0
    assert not _alarms().exists()


@pytest.mark.parametrize("assigned", [True, False])
def test_system_finding_does_not_associate_a_non_system_account(staff_user, assigned):
    """A global account alarm naming a staff account records nothing.

    x_record_system_finding__mutmut_6.

    Changed requirement (Refs #3316): the system scan now checks under the
    account lock whether the account is still its own to report. Before, it
    recorded the alarm without the account and sent the account's id by
    webhook all the same; now it leaves the account to its facility. The
    alarm still never names a non-system account.
    """
    if not assigned:
        User.objects.filter(pk=staff_user.pk).update(facility=None)
    _failures(staff_user, LOCKOUT_THRESHOLD, facility=None)
    finding = {
        "kind": "super_admin_bruteforce",
        "user_id": staff_user.pk,
        "count": LOCKOUT_THRESHOLD,
        "threshold": LOCKOUT_THRESHOLD,
        "window_minutes": int(LOCKOUT_WINDOW.total_seconds() / 60),
    }

    entry = breach_detection.record_system_finding(finding, notify=False)

    assert entry is None
    assert not _alarms().exists()


def test_immediate_alarm_retains_detection_metadata_without_a_webhook(super_admin_user, settings):
    """The detected and stored alarm retain threshold/window and never notify during login.

    x_detect_super_admin_login_bursts__mutmut_19,
    x_detect_super_admin_login_bursts__mutmut_20,
    x_detect_super_admin_login_bursts__mutmut_32,
    x_record_super_admin_login_alarm__mutmut_16,
    x_record_super_admin_login_alarm__mutmut_17.
    """
    _failures(super_admin_user, LOCKOUT_THRESHOLD)
    expected_minutes = int(LOCKOUT_WINDOW.total_seconds() / 60)
    finding = breach_detection.detect_super_admin_login_bursts(super_admin_user)[0]
    assert finding["threshold"] == LOCKOUT_THRESHOLD
    assert finding["window_minutes"] == expected_minutes
    settings.BREACH_NOTIFICATION_WEBHOOK_URL = "https://notifications.example/hook"

    with patch.object(breach_detection, "_post_webhook") as send:
        assert breach_detection.record_super_admin_login_alarm(super_admin_user) == LOCKOUT_THRESHOLD
        send.assert_not_called()

    alarm = _alarms().get()
    assert alarm.user == super_admin_user
    assert alarm.detail["threshold"] == LOCKOUT_THRESHOLD
    assert alarm.detail["window_minutes"] == expected_minutes
