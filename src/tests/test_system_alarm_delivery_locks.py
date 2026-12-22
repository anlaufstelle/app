"""One delivery rule for the alarms of every chain (Refs #3316).

A scan locks the accounts of its candidates for the decision and the write.
A webhook request takes up to five seconds; while it runs, an immediate
alarm of the same account and every administrative change of it must not
wait for that request. So every webhook follows the commit of its alarm:
inside an outer transaction it waits for that transaction's commit and is
dropped with its rollback. A stored alarm that no attempt delivered is sent
by the next run, in a facility's chain as in the system chain. An alarm
gets one attempt per run, its outcome is recorded under the RLS context of
its chain, and the run's marker follows the attempts.
"""

import threading
from concurrent.futures import ThreadPoolExecutor
from io import StringIO
from unittest.mock import patch

import pytest
from django.core.management import CommandError, call_command
from django.db import OperationalError, connection, connections, transaction
from django.test import override_settings

from core.models import AuditLog, Facility, User
from core.services.audit import audit_event, chain
from core.services.compliance import breach_detection
from core.services.compliance.breach_detection import (
    WEBHOOK_DELIVERY_CATEGORY,
    record_finding,
    record_system_finding,
    run_all_detections,
    run_system_detections,
)
from core.services.security import LOCKOUT_THRESHOLD
from tests.test_rls_functional import as_rls_role, rls_test_role  # noqa: F401

A = AuditLog.Action
WEBHOOK = "https://webhook.example.org/"


def _from_another_connection(account, audit_id):
    """Lock the account without waiting and read the alarm, on a second connection."""
    outcome: dict[str, object] = {}
    other = connections.create_connection("default")
    try:
        with other.cursor() as cursor:
            cursor.execute("BEGIN")
            try:
                cursor.execute("SELECT id FROM core_user WHERE id = %s FOR NO KEY UPDATE NOWAIT", [account.pk])
                outcome["account_lock"] = "taken"
            except OperationalError as exc:
                outcome["account_lock"] = type(exc.__cause__ or exc).__name__
            cursor.execute("ROLLBACK")
            cursor.execute("SELECT count(*) FROM core_auditlog WHERE id = %s", [audit_id])
            outcome["alarm_committed"] = cursor.fetchone()[0] == 1
    finally:
        other.close()
    return outcome


@pytest.mark.django_db(transaction=True)
@override_settings(BREACH_NOTIFICATION_WEBHOOK_URL=WEBHOOK)
@pytest.mark.parametrize("delivery", ["new", "retry"])
def test_no_account_lock_is_held_while_a_webhook_is_sent(facility, delivery):
    account = User.objects.create_user(username="private-delivery-name", role=User.Role.SUPER_ADMIN, facility=facility)
    for _ in range(LOCKOUT_THRESHOLD):
        audit_event(A.LOGIN_FAILED, user=account, facility=None)
    if delivery == "retry":
        # The first run fails to deliver; the next run retries and detects the
        # same burst again, so it locks the account again.
        with patch.object(breach_detection, "_post_webhook", return_value=False):
            assert len(run_system_detections()) == 1

    observed: list[dict[str, object]] = []

    def send(payload, *, error_details=None):
        observed.append(_from_another_connection(account, payload["audit_id"]))
        return True

    with patch.object(breach_detection, "_post_webhook", side_effect=send):
        run_system_detections()

    assert observed == [{"account_lock": "taken", "alarm_committed": True}]
    assert connection.in_atomic_block is False
    deliveries = AuditLog.objects.filter(action=A.BREACH_SCAN_COMPLETED, detail__category=WEBHOOK_DELIVERY_CATEGORY)
    assert sorted(deliveries.values_list("detail__result", flat=True)) == (
        ["delivered"] if delivery == "new" else ["delivered", "failed"]
    )


def _deliveries():
    return AuditLog.objects.filter(action=A.BREACH_SCAN_COMPLETED, detail__category=WEBHOOK_DELIVERY_CATEGORY)


@pytest.mark.django_db(transaction=True)
@override_settings(BREACH_NOTIFICATION_WEBHOOK_URL=WEBHOOK)
def test_overlapping_filtered_scans_report_and_deliver_one_export_alarm(facility, staff_user, settings):
    for _ in range(settings.BREACH_EXPORT_THRESHOLD):
        audit_event(A.EXPORT, user=staff_user, facility=facility)
    ready = threading.Barrier(2, timeout=8)
    lock_accounts = breach_detection._lock_finding_accounts

    def overlap(findings):
        # Both runs detected the export before either one takes its first lock.
        assert [finding["user_id"] for finding in findings] == [staff_user.pk]
        ready.wait()
        return lock_accounts(findings)

    def scan():
        try:
            with connection.cursor() as cursor:
                cursor.execute("SET lock_timeout = '10s'")
            call_command("detect_breaches", "--facility", facility.name, stdout=StringIO())
        finally:
            connections.close_all()

    with (
        patch.object(breach_detection, "_lock_finding_accounts", side_effect=overlap),
        patch.object(breach_detection, "_post_webhook", return_value=True) as send,
        ThreadPoolExecutor(max_workers=2) as pool,
    ):
        jobs = [pool.submit(scan) for _ in range(2)]
        for job in jobs:
            job.result(timeout=20)

    alarms = AuditLog.objects.filter(
        action=A.SECURITY_VIOLATION, facility=facility, user=staff_user, detail__kind="mass_export"
    )
    receipts = _deliveries().filter(facility=facility, detail__kind="mass_export", detail__result="delivered")
    assert (alarms.count(), send.call_count, receipts.count()) == (1, 1, 1)
    assert send.call_args.args[0]["audit_id"] == str(alarms.get().pk) == str(receipts.get().target_id)


@pytest.mark.django_db(transaction=True)
@override_settings(BREACH_NOTIFICATION_WEBHOOK_URL=WEBHOOK, BREACH_DELETE_THRESHOLD=2)
def test_overlapping_filtered_scans_report_and_deliver_one_deletion_alarm(facility):
    """No account lock separates the runs here: only the chain lock before the duplicate check does."""
    for _ in range(2):
        audit_event(A.DELETE, user=None, facility=facility)
    ready = threading.Barrier(2, timeout=8)
    lock_chains = breach_detection.lock_chains

    def overlap(facility_ids):
        # Both runs detected the deletions before either one takes the chain lock.
        assert facility_ids == {facility.pk}
        ready.wait()
        return lock_chains(facility_ids)

    def scan():
        try:
            with connection.cursor() as cursor:
                cursor.execute("SET lock_timeout = '10s'")
            call_command("detect_breaches", "--facility", facility.name, stdout=StringIO())
        finally:
            connections.close_all()

    with (
        patch.object(breach_detection, "lock_chains", side_effect=overlap),
        patch.object(breach_detection, "_post_webhook", return_value=True) as send,
        ThreadPoolExecutor(max_workers=2) as pool,
    ):
        jobs = [pool.submit(scan) for _ in range(2)]
        for job in jobs:
            job.result(timeout=20)

    alarms = AuditLog.objects.filter(action=A.SECURITY_VIOLATION)
    assert list(alarms.values_list("facility", "user", "detail__kind", "detail__count")) == [
        (facility.pk, None, "mass_delete", 2)
    ]
    assert [call.args[0]["audit_id"] for call in send.call_args_list] == [str(alarms.get().pk)]
    assert list(_deliveries().values_list("target_id", "detail__result")) == [(str(alarms.get().pk), "delivered")]


class _RunEnded(Exception):
    """The process ends after the commit and before the first delivery is recorded."""


@pytest.mark.django_db(transaction=True)
@override_settings(BREACH_NOTIFICATION_WEBHOOK_URL=WEBHOOK)
@pytest.mark.parametrize("scan", ["system", "command"])
def test_the_next_run_sends_a_stored_alarm_that_was_never_sent(facility, scan):
    account = User.objects.create_user(username="private-unsent-name", role=User.Role.SUPER_ADMIN, facility=facility)
    for _ in range(10):
        audit_event(A.MFA_FAILED, user=account, facility=None)

    def run():
        if scan == "system":
            return run_system_detections()
        call_command("detect_breaches", stdout=StringIO())
        return []

    with patch.object(breach_detection, "_post_webhook", side_effect=_RunEnded), pytest.raises(_RunEnded):
        run()
    (alarm,) = AuditLog.objects.filter(action=A.SECURITY_VIOLATION, user=account)
    assert alarm.detail["kind"] == "mfa_failure_burst"
    assert not _deliveries().exists()

    with patch.object(breach_detection, "_post_webhook", return_value=True) as sent:
        assert run() == []
        assert run() == []
    assert [call.args[0]["audit_id"] for call in sent.call_args_list] == [str(alarm.pk)]
    assert list(_deliveries().values_list("target_id", "detail__result")) == [(str(alarm.pk), "delivered")]


class _Rollback(Exception):
    pass


@pytest.mark.django_db(transaction=True)
@override_settings(BREACH_NOTIFICATION_WEBHOOK_URL=WEBHOOK)
@pytest.mark.parametrize("outcome", ["commit", "rollback"])
def test_inside_an_outer_transaction_the_webhook_follows_its_commit(facility, outcome):
    account = User.objects.create_user(username="private-outer-name", role=User.Role.SUPER_ADMIN, facility=facility)
    for _ in range(10):
        audit_event(A.MFA_FAILED, user=account, facility=None)

    with patch.object(breach_detection, "_post_webhook", return_value=True) as sent:
        try:
            with transaction.atomic():
                (alarm,) = run_system_detections()
                assert sent.call_args_list == []
                if outcome == "rollback":
                    raise _Rollback
        except _Rollback:
            pass

    if outcome == "commit":
        assert [call.args[0]["audit_id"] for call in sent.call_args_list] == [str(alarm.pk)]
        assert list(_deliveries().values_list("target_id", "detail__result")) == [(str(alarm.pk), "delivered")]
    else:
        assert sent.call_args_list == []
        assert not AuditLog.objects.filter(action=A.SECURITY_VIOLATION).exists()
        assert not _deliveries().exists()


def _demoted_before_the_lock(account):
    """Commit the demotion of *account* on another connection once the scan named its candidates."""
    original = breach_detection._lock_finding_accounts
    done: list[str] = []

    def demote():
        try:
            User.objects.filter(pk=account.pk).update(role=User.Role.STAFF)
            done.append("committed")
        finally:
            connections.close_all()

    def lock(findings):
        if not done:
            demoting = threading.Thread(target=demote)
            demoting.start()
            demoting.join(timeout=30)
        return original(findings)

    return patch.object(breach_detection, "_lock_finding_accounts", side_effect=lock)


def _facility_failures(account, facility, count=10):
    for _ in range(count):
        audit_event(A.MFA_FAILED, user=account, facility=facility)


@pytest.mark.django_db(transaction=True)
@override_settings(BREACH_NOTIFICATION_WEBHOOK_URL=WEBHOOK)
@pytest.mark.parametrize("stored_by", ["facility scan", "command", "system scan after a demotion"])
def test_the_next_run_sends_a_stored_facility_alarm_that_was_never_sent(facility, stored_by):
    """Changed requirement (Refs #3316): an unsent alarm of a facility's chain is caught up like a system alarm."""
    if stored_by == "system scan after a demotion":
        account = User.objects.create_user(
            username="private-handed-name", role=User.Role.SUPER_ADMIN, facility=facility
        )
        _facility_failures(account, None)
    else:
        account = User.objects.create_user(username="private-unsent-name", role=User.Role.STAFF, facility=facility)
        _facility_failures(account, facility)

    def first_run():
        if stored_by == "facility scan":
            return run_all_detections(facility)
        if stored_by == "command":
            return call_command("detect_breaches", stdout=StringIO())
        with _demoted_before_the_lock(account):
            return run_system_detections()

    with patch.object(breach_detection, "_post_webhook", side_effect=_RunEnded), pytest.raises(_RunEnded):
        first_run()
    (alarm,) = AuditLog.objects.filter(action=A.SECURITY_VIOLATION, user=account)
    assert (alarm.detail["kind"], alarm.facility_id) == ("mfa_failure_burst", facility.pk)
    assert not _deliveries().exists()

    with patch.object(breach_detection, "_post_webhook", return_value=True) as sent:
        call_command("detect_breaches", stdout=StringIO())
        call_command("detect_breaches", stdout=StringIO())
    assert [call.args[0]["audit_id"] for call in sent.call_args_list] == [str(alarm.pk)]
    assert list(_deliveries().values_list("target_id", "detail__result", "facility_id")) == [
        (str(alarm.pk), "delivered", facility.pk)
    ]


@pytest.mark.django_db(transaction=True)
@override_settings(BREACH_NOTIFICATION_WEBHOOK_URL=WEBHOOK)
@pytest.mark.parametrize("outcome", ["commit", "rollback"])
@pytest.mark.parametrize("path", ["facility scan", "retry", "record_finding", "record_system_finding"])
def test_every_delivery_path_follows_the_commit_of_an_outer_transaction(facility, path, outcome):
    """No webhook leaves before the outer commit, and none after a rollback, on any path."""
    staff = User.objects.create_user(username="private-nested-name", role=User.Role.STAFF, facility=facility)
    system = User.objects.create_user(username="private-nested-system", role=User.Role.SUPER_ADMIN, facility=None)
    if path == "record_system_finding":
        _facility_failures(system, None)
    else:
        _facility_failures(staff, facility)
    candidate = {
        "kind": "mfa_failure_burst",
        "user_id": (system if path == "record_system_finding" else staff).pk,
        "count": 10,
        "threshold": 10,
        "window_minutes": 60,
    }
    earlier = []
    if path == "retry":
        with patch.object(breach_detection, "_post_webhook", return_value=False):
            earlier = run_all_detections(facility)
        assert list(_deliveries().values_list("detail__result", flat=True)) == ["failed"]

    def store():
        if path in ("facility scan", "retry"):
            return run_all_detections(facility)
        if path == "record_finding":
            return [record_finding(facility, candidate)]
        return [record_system_finding(candidate)]

    with patch.object(breach_detection, "_post_webhook", return_value=True) as sent:
        try:
            with transaction.atomic():
                stored = store()
                assert sent.call_args_list == []
                if outcome == "rollback":
                    raise _Rollback
        except _Rollback:
            pass

    expected = [str(entry.pk) for entry in (earlier or stored)]
    assert len(expected) == 1
    if outcome == "commit":
        assert [call.args[0]["audit_id"] for call in sent.call_args_list] == expected
        assert _deliveries().filter(detail__result="delivered").count() == 1
    else:
        assert sent.call_args_list == []
        assert not _deliveries().filter(detail__result="delivered").exists()
        assert AuditLog.objects.filter(action=A.SECURITY_VIOLATION).count() == len(earlier)


@pytest.mark.django_db(transaction=True)
@override_settings(BREACH_NOTIFICATION_WEBHOOK_URL=WEBHOOK)
def test_while_a_facility_webhook_is_sent_only_the_delivery_lock_of_its_chain_is_held(facility):
    account = User.objects.create_user(username="private-sending-name", role=User.Role.STAFF, facility=facility)
    _facility_failures(account, facility)
    observed: list[dict[str, object]] = []

    def send(payload, *, error_details=None):
        seen = _from_another_connection(account, payload["audit_id"])
        other = connections.create_connection("default")
        try:
            with other.cursor() as cursor:
                cursor.execute(
                    "SELECT pg_try_advisory_lock(hashtextextended(%s, 0))", [f"facility-breach-delivery-{facility.pk}"]
                )
                seen["delivery_lock_free"] = cursor.fetchone()[0]
                cursor.execute("BEGIN")
                cursor.execute(
                    "SELECT pg_try_advisory_xact_lock(hashtext(%s))", [chain.advisory_lock_name(facility.pk)]
                )
                seen["chain_lock_free"] = cursor.fetchone()[0]
                cursor.execute("ROLLBACK")
        finally:
            other.close()
        observed.append(seen)
        return True

    with patch.object(breach_detection, "_post_webhook", side_effect=send):
        (alarm,) = run_all_detections(facility)

    assert observed == [
        {"account_lock": "taken", "alarm_committed": True, "delivery_lock_free": False, "chain_lock_free": True}
    ]
    assert connection.in_atomic_block is False
    # The session lock ended with the delivery.
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND pid = pg_backend_pid() AND granted"
        )
        assert cursor.fetchone()[0] == 0
    assert list(_deliveries().values_list("target_id", "detail__result")) == [(str(alarm.pk), "delivered")]


@pytest.mark.django_db(transaction=True)
@override_settings(BREACH_NOTIFICATION_WEBHOOK_URL=WEBHOOK)
def test_an_alarm_handed_to_the_system_chain_gets_one_attempt_per_run(facility):
    """Promoted during the facility's scan: that scan sends the system alarm, the run's system scan not again."""
    account = User.objects.create_user(username="private-once-name", role=User.Role.STAFF, facility=facility)
    _facility_failures(account, None)
    original = breach_detection._lock_finding_accounts
    promoted: list[str] = []

    def promote():
        try:
            User.objects.filter(pk=account.pk).update(role=User.Role.SUPER_ADMIN)
            promoted.append("committed")
        finally:
            connections.close_all()

    def lock(findings):
        if not promoted:
            promoting = threading.Thread(target=promote)
            promoting.start()
            promoting.join(timeout=30)
        return original(findings)

    with (
        patch.object(breach_detection, "_lock_finding_accounts", side_effect=lock),
        patch.object(breach_detection, "_post_webhook", return_value=False) as failed,
        pytest.raises(CommandError, match="failed 1 time"),
    ):
        call_command("detect_breaches", stdout=StringIO())

    (alarm,) = AuditLog.objects.filter(action=A.SECURITY_VIOLATION, user=account)
    assert alarm.facility_id is None
    assert [call.args[0]["audit_id"] for call in failed.call_args_list] == [str(alarm.pk)]
    assert list(_deliveries().values_list("target_id", "detail__result")) == [(str(alarm.pk), "failed")]

    # The next run retries it, once.
    with patch.object(breach_detection, "_post_webhook", return_value=True) as retried:
        call_command("detect_breaches", stdout=StringIO())
    assert [call.args[0]["audit_id"] for call in retried.call_args_list] == [str(alarm.pk)]


@pytest.mark.django_db(transaction=True)
@override_settings(BREACH_NOTIFICATION_WEBHOOK_URL=WEBHOOK)
def test_a_filtered_run_sends_only_the_system_alarm_it_handed_over(facility):
    """``--facility`` omits the system scan: other open system alarms wait for a full run."""
    waiting = User.objects.create_user(username="private-waiting-name", role=User.Role.SUPER_ADMIN, facility=None)
    _facility_failures(waiting, None)
    with patch.object(breach_detection, "_post_webhook", side_effect=_RunEnded), pytest.raises(_RunEnded):
        run_system_detections()
    (older,) = AuditLog.objects.filter(action=A.SECURITY_VIOLATION, user=waiting)
    account = User.objects.create_user(username="private-filtered-name", role=User.Role.STAFF, facility=facility)
    _facility_failures(account, facility)
    original_lock = breach_detection._lock_finding_accounts

    def promote_then_lock(findings):
        User.objects.filter(pk=account.pk).update(role=User.Role.SUPER_ADMIN)
        return original_lock(findings)

    with (
        patch.object(breach_detection, "_lock_finding_accounts", side_effect=promote_then_lock),
        patch.object(breach_detection, "_post_webhook", return_value=True) as sent,
    ):
        call_command("detect_breaches", "--facility", facility.name, stdout=StringIO())
    (handed,) = AuditLog.objects.filter(action=A.SECURITY_VIOLATION, user=account)
    assert handed.facility_id is None
    assert [call.args[0]["audit_id"] for call in sent.call_args_list] == [str(handed.pk)]

    with patch.object(breach_detection, "_post_webhook", return_value=True) as sent:
        call_command("detect_breaches", stdout=StringIO())
    assert [call.args[0]["audit_id"] for call in sent.call_args_list] == [str(older.pk)]


@pytest.mark.django_db(transaction=True)
@override_settings(BREACH_NOTIFICATION_WEBHOOK_URL=WEBHOOK)
def test_a_full_run_delivers_the_alarm_of_a_facility_created_meanwhile(facility, organization):
    """The run never scans that facility, but the account moves there before the decision about its burst."""
    account = User.objects.create_user(username="private-opened-name", role=User.Role.STAFF, facility=facility)
    _facility_failures(account, None)
    original_lock = breach_detection._lock_finding_accounts
    opened: list[Facility] = []

    def open_and_move():
        try:
            opened.append(Facility.objects.create(organization=organization, name="Opened meanwhile"))
            User.objects.filter(pk=account.pk).update(facility=opened[0])
        finally:
            connections.close_all()

    def lock(findings):
        if not opened:
            moving = threading.Thread(target=open_and_move)
            moving.start()
            moving.join(timeout=30)
        return original_lock(findings)

    out = StringIO()
    with (
        patch.object(breach_detection, "_lock_finding_accounts", side_effect=lock),
        patch.object(breach_detection, "_post_webhook", return_value=True) as sent,
    ):
        call_command("detect_breaches", stdout=out)
        (alarm,) = AuditLog.objects.filter(action=A.SECURITY_VIOLATION)
        assert (alarm.user, alarm.facility, alarm.detail["kind"]) == (account, opened[0], "mfa_failure_burst")
        assert [call.args[0]["audit_id"] for call in sent.call_args_list] == [str(alarm.pk)]
        assert f"  [Opened meanwhile] mfa_failure_burst - count=10 (audit_id={alarm.pk})" in out.getvalue()
        assert "1 neue Breach-Finding(s)" in out.getvalue()

        call_command("detect_breaches", stdout=StringIO())
    assert sent.call_count == 1
    assert AuditLog.objects.filter(action=A.SECURITY_VIOLATION).count() == 1


def _run_markers():
    return AuditLog.objects.filter(action=A.BREACH_SCAN_COMPLETED, target_type="BreachScanRun")


@pytest.mark.django_db(transaction=True)
@override_settings(BREACH_NOTIFICATION_WEBHOOK_URL=WEBHOOK)
@pytest.mark.parametrize("delivered", [False, True], ids=["failed", "delivered"])
def test_inside_an_outer_transaction_the_run_marker_follows_the_deliveries(facility, delivered):
    """The marker reports the run's deliveries, so it waits for them: no success before a webhook was sent."""
    account = User.objects.create_user(username="private-marker-name", role=User.Role.SUPER_ADMIN, facility=None)
    _facility_failures(account, None)

    def run():
        with transaction.atomic():
            call_command("detect_breaches", stdout=StringIO())
            assert sent.call_args_list == []
            assert not _run_markers().exists()

    with patch.object(breach_detection, "_post_webhook", return_value=delivered) as sent:
        if delivered:
            run()
        else:
            with pytest.raises(CommandError, match="failed 1 time"):
                run()

    assert len(sent.call_args_list) == 1
    (marker,) = _run_markers()
    assert marker.detail["job_run"]["status"] == ("success" if delivered else "failed")
    assert marker.timestamp > _deliveries().get().timestamp


@pytest.mark.django_db(transaction=True)
@override_settings(BREACH_NOTIFICATION_WEBHOOK_URL=WEBHOOK)
def test_the_delivery_of_a_handed_over_alarm_is_recorded_under_row_level_security(
    facility,
    rls_test_role,  # noqa: F811
):
    """The system scan restores its caller's context; the delivery row of a facility's alarm needs that facility's."""
    account = User.objects.create_user(username="private-rls-name", role=User.Role.SUPER_ADMIN, facility=facility)
    _facility_failures(account, None)

    with (
        _demoted_before_the_lock(account),
        patch.object(breach_detection, "_post_webhook", return_value=True) as sent,
        as_rls_role(rls_test_role, facility_id="") as cursor,
    ):
        cursor.execute("SELECT set_config('app.is_super_admin', '', false)")
        (alarm,) = run_system_detections()
        cursor.execute("SELECT current_setting('app.current_facility_id', true)")
        assert cursor.fetchone()[0] == ""

    assert alarm.facility_id == facility.pk
    assert [call.args[0]["audit_id"] for call in sent.call_args_list] == [str(alarm.pk)]
    assert list(_deliveries().values_list("target_id", "detail__result", "facility_id")) == [
        (str(alarm.pk), "delivered", facility.pk)
    ]


@pytest.mark.django_db(transaction=True)
@override_settings(BREACH_NOTIFICATION_WEBHOOK_URL=WEBHOOK)
def test_run_marker_counts_failures_after_a_transaction_local_bypass_ends(
    facility,
    rls_test_role,  # noqa: F811
):
    account = User.objects.create_user(username="local-scan", role=User.Role.STAFF, facility=facility)
    _facility_failures(account, facility)
    with as_rls_role(rls_test_role, facility_id="") as cursor:
        cursor.execute("SELECT set_config('app.is_super_admin', '', false)")
        with patch.object(breach_detection, "_post_webhook", return_value=False) as sent:
            with pytest.raises(CommandError, match="failed 1 time"), transaction.atomic():
                cursor.execute("SELECT set_config('app.is_super_admin', 'true', true)")
                call_command("detect_breaches", stdout=StringIO())
                sent.assert_not_called()
        sent.assert_called_once()
        cursor.execute("SELECT current_setting('app.is_super_admin', true)")
        assert cursor.fetchone()[0] == ""
    assert _run_markers().get().detail["job_run"]["status"] == "failed"
    assert _deliveries().get().detail["result"] == "failed"
