"""Who reports a sign-in alarm is decided under the account's lock (Refs #3316).

The scans only name candidates, read without regard to the account's role
or facility. A role or facility that changes at any point of a run must
neither lose the alarm nor raise it twice: under the lock the current
account decides which scope counts which rows, the burst is counted there,
and the alarm goes to that scope within the same run, with the count of the
rows that scope counts then. One alarm per kind and account stands for 24
hours, wherever it was recorded, and keeps its count. Every webhook of an
alarm is built from the stored entry.
"""

import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from io import StringIO
from queue import Queue
from time import monotonic, sleep
from unittest.mock import patch

import pytest
from django.core.management import CommandError, call_command
from django.db import connection, connections, transaction
from django.test import override_settings

from core.models import AuditLog, Facility, User
from core.services.audit import audit_event
from core.services.compliance import breach_detection
from core.services.compliance.breach_detection import (
    WEBHOOK_DELIVERY_CATEGORY,
    run_all_detections,
    run_system_detections,
)
from tests.test_rls_functional import as_rls_role, rls_test_role  # noqa: F401
from tests.test_system_account_scope import _backdate

A = AuditLog.Action
WEBHOOK = "https://webhook.example.org/"


def _alarms(**filters):
    return AuditLog.objects.filter(action=A.SECURITY_VIOLATION, **filters)


@pytest.mark.django_db(transaction=True)
@override_settings(BREACH_NOTIFICATION_WEBHOOK_URL=WEBHOOK)
def test_an_account_demoted_during_the_scan_warns_its_facility_in_the_same_run(facility):
    """Changed requirement (Refs #3316): the system scan hands the burst to the
    facility within the same run instead of leaving it to the next facility scan."""
    account = User.objects.create_user(username="private-scan-name", role=User.Role.SUPER_ADMIN, facility=facility)
    for _ in range(10):
        audit_event(A.MFA_FAILED, user=account, facility=None)
    observed: dict[str, object] = {}
    original_lock = breach_detection._lock_finding_accounts

    def demote():
        try:
            User.objects.filter(pk=account.pk).update(role=User.Role.STAFF)
            observed["demotion"] = "committed"
        except Exception as exc:  # noqa: BLE001 - the outcome is asserted below
            observed["demotion"] = type(exc).__name__
        finally:
            connections.close_all()

    def lock_after_the_demotion(findings):
        # The first call comes after the detection and before any write.
        if "demotion" not in observed:
            demoting = threading.Thread(target=demote)
            demoting.start()
            demoting.join(timeout=30)
        return original_lock(findings)

    with (
        patch.object(breach_detection, "_lock_finding_accounts", side_effect=lock_after_the_demotion),
        patch.object(breach_detection, "_post_webhook", return_value=True) as send,
    ):
        (warning,) = run_system_detections()
        assert observed["demotion"] == "committed"
        assert not _alarms(facility__isnull=True).exists()

        assert run_all_detections(facility) == []
        assert run_system_detections() == []
    assert (warning.detail["kind"], warning.detail["count"]) == ("mfa_failure_burst", 10)
    assert (warning.user_id, warning.facility_id) == (account.pk, facility.pk)
    assert [(call.args[0]["user_id"], call.args[0]["audit_id"]) for call in send.call_args_list] == [
        (account.pk, str(warning.pk))
    ]


@pytest.mark.django_db(transaction=True)
@override_settings(BREACH_NOTIFICATION_WEBHOOK_URL=WEBHOOK)
@pytest.mark.parametrize("assigned", [True, False], ids=["assigned", "unassigned"])
def test_the_first_delivery_and_the_retry_send_the_stored_alarm(facility, assigned):
    account = User.objects.create_user(
        username="private-retry-name", role=User.Role.SUPER_ADMIN, facility=facility if assigned else None
    )
    for _ in range(10):
        audit_event(A.MFA_FAILED, user=account, facility=None)

    with patch.object(breach_detection, "_post_webhook", return_value=False) as failed:
        (alarm,) = run_system_detections()
    with patch.object(breach_detection, "_post_webhook", return_value=True) as retried:
        assert run_system_detections() == []

    (first,) = [call.args[0] for call in failed.call_args_list]
    (retry,) = [call.args[0] for call in retried.call_args_list]
    assert first == retry == breach_detection._payload_from_entry(alarm)
    assert (first["user_id"], first["facility"], first["audit_id"]) == (account.pk, None, str(alarm.pk))


@contextmanager
def _changed_after_the_detection(account, *, by_system_scan, **changes):
    """Commit *changes* to *account* on another connection right after a scan detected its burst.

    The change lands between the detection and the account lock, as a
    concurrent administrative change would.
    """
    observed: dict[str, object] = {}
    original = breach_detection.detect_mfa_failure_burst

    def change():
        try:
            User.objects.filter(pk=account.pk).update(**changes)
            observed["change"] = "committed"
        except Exception as exc:  # noqa: BLE001 - the outcome is asserted by the caller
            observed["change"] = type(exc).__name__
        finally:
            connections.close_all()

    def detect(facility, **kwargs):
        findings = original(facility, **kwargs)
        if (
            "change" not in observed
            and (facility is None) == by_system_scan
            and any(finding["user_id"] == account.pk for finding in findings)
        ):
            changing = threading.Thread(target=change)
            changing.start()
            changing.join(timeout=30)
        return findings

    with patch.object(breach_detection, "detect_mfa_failure_burst", side_effect=detect):
        yield observed


@contextmanager
def _changed_before_the_system_scan(account, **changes):
    """Commit *changes* to *account* on another connection after the facility scans, before the system scan reads."""
    observed: dict[str, object] = {}
    original = breach_detection.detect_anonymous_login_bursts

    def change():
        try:
            User.objects.filter(pk=account.pk).update(**changes)
            observed["change"] = "committed"
        except Exception as exc:  # noqa: BLE001 - the outcome is asserted by the caller
            observed["change"] = type(exc).__name__
        finally:
            connections.close_all()

    def detect():
        # The first heuristic of the system scan: no account heuristic has read yet.
        if "change" not in observed:
            changing = threading.Thread(target=change)
            changing.start()
            changing.join(timeout=30)
        return original()

    with patch.object(breach_detection, "detect_anonymous_login_bursts", side_effect=detect):
        yield observed


def _central_failures(account, count, *, minutes_ago=0):
    rows = [audit_event(A.MFA_FAILED, user=account, facility=None) for _ in range(count)]
    if minutes_ago:
        _backdate(rows, minutes=minutes_ago)
    return rows


def _alarm_rows(account):
    return [
        (alarm.detail["kind"], alarm.detail["count"], alarm.facility_id)
        for alarm in _alarms(user=account).order_by("timestamp")
    ]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("demoted", ["before the system scan", "after its detection"])
def test_a_demotion_after_the_facility_step_keeps_the_stored_system_alarm(facility, demoted):
    """The facility step has already committed the system alarm before either demotion.

    The system step must not warn the facility a second time (Refs #3316).
    """
    account = User.objects.create_user(username="private-demoted-name", role=User.Role.SUPER_ADMIN, facility=facility)
    _central_failures(account, 10, minutes_ago=30)
    changed = (
        _changed_before_the_system_scan(account, role=User.Role.STAFF)
        if demoted == "before the system scan"
        else _changed_after_the_detection(account, by_system_scan=True, role=User.Role.STAFF)
    )

    out = StringIO()
    with changed as observed:
        call_command("detect_breaches", stdout=out)
    assert observed["change"] == "committed"

    assert _alarm_rows(account) == [("mfa_failure_burst", 10, None)]
    (alarm,) = _alarms(user=account)
    # The line names the chain that recorded the alarm, not the scan that found its candidate.
    assert [line for line in out.getvalue().splitlines() if "mfa_failure_burst" in line] == [
        f"  [system] mfa_failure_burst - count=10 (audit_id={alarm.pk})"
    ]
    call_command("detect_breaches", stdout=StringIO())
    assert _alarm_rows(account) == [("mfa_failure_burst", 10, None)]


@pytest.mark.django_db(transaction=True)
def test_a_move_between_two_facility_scans_keeps_the_alarm(facility, second_facility):
    """Moved into a facility scanned already, out of one not scanned yet: neither facility scan sees the burst."""
    scanned_first, scanned_later = list(Facility.objects.all())  # the command's order
    account = User.objects.create_user(username="private-moved-name", role=User.Role.STAFF, facility=scanned_later)
    _central_failures(account, 10, minutes_ago=30)
    observed: dict[str, object] = {}

    def move():
        try:
            User.objects.filter(pk=account.pk).update(facility=scanned_first)
            observed["move"] = "committed"
        finally:
            connections.close_all()

    def scan(scanned, **kwargs):
        entries = run_all_detections(scanned, **kwargs)
        if "move" not in observed:
            moving = threading.Thread(target=move)
            moving.start()
            moving.join(timeout=30)
        return entries

    out = StringIO()
    with patch("core.management.commands.detect_breaches.run_all_detections", side_effect=scan):
        call_command("detect_breaches", stdout=out)
    assert observed["move"] == "committed"

    assert _alarm_rows(account) == [("mfa_failure_burst", 10, scanned_first.pk)]
    assert f"  [{scanned_first.name}] mfa_failure_burst - count=10" in out.getvalue()


@pytest.mark.django_db(transaction=True)
def test_a_promotion_during_the_command_records_the_alarm_centrally(facility):
    """A promotion after the facility scan's detection leaves no facility alarm about a system account."""
    account = User.objects.create_user(username="private-promoted-name", role=User.Role.STAFF, facility=facility)
    _central_failures(account, 10)

    out = StringIO()
    with _changed_after_the_detection(account, by_system_scan=False, role=User.Role.SUPER_ADMIN) as observed:
        call_command("detect_breaches", stdout=out)
    assert observed["change"] == "committed"

    assert _alarm_rows(account) == [("mfa_failure_burst", 10, None)]
    (alarm,) = _alarms(user=account)
    assert [line for line in out.getvalue().splitlines() if "mfa_failure_burst" in line] == [
        f"  [system] mfa_failure_burst - count=10 (audit_id={alarm.pk})"
    ]
    call_command("detect_breaches", stdout=StringIO())
    assert _alarm_rows(account) == [("mfa_failure_burst", 10, None)]


@pytest.mark.django_db(transaction=True)
def test_a_promotion_before_the_lock_counts_every_row_of_the_system_account(facility):
    """Ten central rows of an account without a facility, six in a chain: promoted, the system scan counts all 16."""
    account = User.objects.create_user(username="private-widened-name", role=User.Role.STAFF, facility=None)
    for _ in range(6):
        audit_event(A.MFA_FAILED, user=account, facility=facility)
    _central_failures(account, 10)

    with _changed_after_the_detection(account, by_system_scan=True, role=User.Role.SUPER_ADMIN) as observed:
        (alarm,) = run_system_detections()
    assert observed["change"] == "committed"

    assert (alarm.detail["kind"], alarm.detail["count"], alarm.facility_id) == ("mfa_failure_burst", 16, None)


@pytest.mark.django_db
def test_a_stored_alarm_keeps_its_count_and_stands_alone_when_more_rows_count(facility):
    """The rule for a stored alarm: 24 hours per kind and account, its count is not rewritten."""
    account = User.objects.create_user(username="private-standing-name", role=User.Role.STAFF, facility=None)
    for _ in range(6):
        audit_event(A.MFA_FAILED, user=account, facility=facility)
    _central_failures(account, 10)
    (alarm,) = run_system_detections()
    assert alarm.detail["count"] == 10

    # Promoted, the system scan counts the six rows in the facility's chain as well.
    User.objects.filter(pk=account.pk).update(role=User.Role.SUPER_ADMIN)
    assert breach_detection.detect_mfa_failure_burst(None, user=account)[0]["count"] == 16

    assert run_system_detections() == []
    assert run_all_detections(facility) == []
    assert _alarm_rows(account) == [("mfa_failure_burst", 10, None)]


@pytest.mark.django_db
def test_an_alarm_stands_for_later_attempts_in_the_chain_that_reports_the_account_next(facility):
    """A central alarm also covers attempts after a demotion: no second alarm of the kind within 24 hours."""
    account = User.objects.create_user(username="private-covered-name", role=User.Role.SUPER_ADMIN, facility=facility)
    _central_failures(account, 10)
    (alarm,) = run_system_detections()
    User.objects.filter(pk=account.pk).update(role=User.Role.STAFF)
    for _ in range(10):
        audit_event(A.MFA_FAILED, user=account, facility=facility)

    assert run_all_detections(facility) == []
    assert run_system_detections() == []
    assert _alarm_rows(account) == [("mfa_failure_burst", 10, None)]
    assert alarm.facility_id is None


@pytest.mark.django_db(transaction=True)
def test_an_alarm_counts_only_the_rows_of_the_scope_that_records_it(facility):
    """Demoted without a facility, the system scan counts the central rows only, not the facility's."""
    account = User.objects.create_user(username="private-mixed-name", role=User.Role.SUPER_ADMIN, facility=facility)
    for _ in range(6):
        audit_event(A.MFA_FAILED, user=account, facility=facility)
    _central_failures(account, 10)

    with _changed_after_the_detection(account, by_system_scan=True, role=User.Role.STAFF, facility=None) as observed:
        (alarm,) = run_system_detections()
    assert observed["change"] == "committed"

    assert (alarm.detail["kind"], alarm.detail["count"], alarm.facility_id) == ("mfa_failure_burst", 10, None)
    assert run_all_detections(facility) == []


@pytest.mark.django_db(transaction=True)
def test_a_detected_burst_below_the_threshold_once_counted_again_records_nothing(facility):
    """Six facility rows and four central rows: after the demotion without a facility no scope reaches ten."""
    account = User.objects.create_user(username="private-split-name", role=User.Role.SUPER_ADMIN, facility=facility)
    for _ in range(6):
        audit_event(A.MFA_FAILED, user=account, facility=facility)
    _central_failures(account, 4)

    with _changed_after_the_detection(account, by_system_scan=True, role=User.Role.STAFF, facility=None) as observed:
        assert run_system_detections() == []
    assert observed["change"] == "committed"
    assert run_all_detections(facility) == []
    assert _alarm_rows(account) == []


@pytest.mark.django_db
def test_central_failures_warn_once_after_the_account_moves_to_another_facility(facility, second_facility):
    """The 24-hour duplicate check of a sign-in alarm follows the kind and the account, not its facility."""
    account = User.objects.create_user(username="private-moving-name", role=User.Role.STAFF, facility=facility)
    _central_failures(account, 10)
    (warning,) = run_all_detections(facility)
    User.objects.filter(pk=account.pk).update(facility=second_facility)

    assert run_all_detections(second_facility) == []
    assert run_system_detections() == []
    assert run_all_detections(facility) == []
    assert _alarm_rows(account) == [("mfa_failure_burst", 10, facility.pk)]
    assert warning.facility_id == facility.pk


@pytest.mark.django_db
def test_a_moved_accounts_rows_in_its_former_facility_still_count_there(facility, second_facility):
    """Rows in a facility's chain stay that facility's, also after the account moved on."""
    account = User.objects.create_user(username="private-former-name", role=User.Role.STAFF, facility=second_facility)
    for _ in range(10):
        audit_event(A.MFA_FAILED, user=account, facility=facility)

    assert run_all_detections(second_facility) == []
    assert _alarm_rows(account) == []
    (warning,) = run_all_detections(facility)
    assert (warning.detail["count"], warning.facility_id, warning.user_id) == (10, facility.pk, account.pk)


@pytest.mark.django_db(transaction=True)
@override_settings(BREACH_DETECTION_WINDOW_MINUTES=60, BREACH_DETECTION_LONG_WINDOW_MINUTES=30)
@pytest.mark.parametrize("filtered", [False, True], ids=["full", "former-only"])
@pytest.mark.parametrize("reverse", [False, True], ids=["first-to-second", "second-to-first"])
def test_distributed_login_window_follows_the_account_move(facility, second_facility, filtered, reverse):
    former, current = (second_facility, facility) if reverse else (facility, second_facility)
    account = User.objects.create_user(username="moved-account", role=User.Role.STAFF, facility=former)
    failures = [
        audit_event(A.LOGIN_FAILED, user=account, facility=former, ip_address=f"192.0.2.{number}")
        for number in range(1, 11)
    ]
    _backdate(failures, minutes=40)
    account.facility = current
    account.save()

    arguments = ["--facility", former.name] if filtered else []
    call_command("detect_breaches", *arguments, stdout=StringIO())

    assert _alarm_rows(account) == [("distributed_login_attack", 10, former.pk)]


def _move_account_between_login_failures(former, current, in_current):
    account = User.objects.create_user(username="moved-account", role=User.Role.STAFF, facility=former)
    for _ in range(3):
        audit_event(A.LOGIN_FAILED, user=account, facility=former)
    account.facility = current
    account.save()
    for _ in range(in_current):
        audit_event(A.LOGIN_FAILED, user=account, facility=current)
    return account


def _seen_by(role, scope):
    """The alarms and deliveries the app role reads in the context of one facility."""
    with as_rls_role(role, facility_id=scope.pk) as cursor:
        cursor.execute("SELECT set_config('app.is_super_admin', '', false)")
        cursor.execute("SELECT current_user, row_security_active('core_auditlog')")
        assert cursor.fetchone() == (role, True)
        alarms = [
            (alarm.user_id, alarm.facility_id, alarm.detail["kind"], alarm.detail["count"]) for alarm in _alarms()
        ]
        return alarms, AuditLog.objects.filter(detail__category=WEBHOOK_DELIVERY_CATEGORY).count()


@pytest.mark.django_db(transaction=True)
@override_settings(BREACH_NOTIFICATION_WEBHOOK_URL=WEBHOOK, BREACH_FAILED_LOGIN_THRESHOLD=2)
@pytest.mark.parametrize("move", ["first to second", "second to first"])
@pytest.mark.parametrize("scanned", ["former", "current"])
@pytest.mark.parametrize(("in_current", "responsible"), [(2, "current"), (1, "former")])
def test_a_filtered_run_warns_only_the_responsible_facility_of_a_moved_account(
    facility,
    second_facility,
    rls_test_role,  # noqa: F811
    move,
    scanned,
    in_current,
    responsible,
):
    """``--facility`` selects whose log is checked, not who is warned.

    The current facility comes first; the former one warns only if its log
    alone reaches the threshold. The run checks as the app role in a system
    context, and each facility reads the result in its own context.
    """
    former, current = (facility, second_facility) if move == "first to second" else (second_facility, facility)
    account = _move_account_between_login_failures(former, current, in_current)
    sites = {"former": former, "current": current}
    warned = sites[responsible]
    (other,) = {former, current} - {warned}

    def run(*arguments):
        out = StringIO()
        with as_rls_role(rls_test_role, facility_id="") as cursor:
            cursor.execute("SELECT set_config('app.is_super_admin', 'true', false)")
            try:
                call_command("detect_breaches", *arguments, stdout=out)
            finally:
                cursor.execute("SELECT set_config('app.is_super_admin', '', false)")
        return out.getvalue()

    count = {"former": 3, "current": in_current}[responsible]
    alone_below_the_threshold = scanned == "current" and in_current == 1
    with patch.object(breach_detection, "_post_webhook", return_value=True) as send:
        output = run("--facility", sites[scanned].name)
        if alone_below_the_threshold:
            # The checked log has no burst, so this run names no account.
            assert "Keine neuen Breach-Findings." in output
            assert (_seen_by(rls_test_role, warned), send.call_count) == (([], 0), 0)
            output = run("--facility", former.name)
        assert f"[{warned.name}] failed_login_burst - count={count} " in output
        assert other.name not in output

        for arguments in (["--facility", former.name], ["--facility", current.name], []):
            assert "Keine neuen Breach-Findings." in run(*arguments)

    assert _seen_by(rls_test_role, warned) == ([(account.pk, warned.pk, "failed_login_burst", count)], 1)
    assert _seen_by(rls_test_role, other) == ([], 0)
    (payload,) = [call.args[0] for call in send.call_args_list]
    assert (payload["facility"], payload["user_id"], payload["count"]) == (warned.name, account.pk, count)
    assert payload["audit_id"] == str(_alarms().get().pk)


@pytest.mark.django_db(transaction=True)
@override_settings(BREACH_NOTIFICATION_WEBHOOK_URL=WEBHOOK, BREACH_FAILED_LOGIN_THRESHOLD=2)
@pytest.mark.parametrize("full_scan", [False, True], ids=["current-facility", "full-scan"])
def test_only_a_scan_covering_the_stored_alarm_retries_delivery_after_a_move(facility, second_facility, full_scan):
    former, current = facility, second_facility
    account = _move_account_between_login_failures(former, current, in_current=2)
    retry_args = [] if full_scan else ["--facility", current.name]
    out = StringIO()
    with patch.object(breach_detection, "_post_webhook", side_effect=[False, True]) as send:
        with pytest.raises(CommandError, match="webhook delivery failed"):
            call_command("detect_breaches", "--facility", former.name, stdout=out)
        alarm = _alarms().get()
        assert (alarm.facility_id, alarm.user_id) == (current.pk, account.pk)
        assert f"[{current.name}] failed_login_burst - count=2 (audit_id={alarm.pk})" in out.getvalue()
        assert send.call_count == 1
        assert send.call_args.args[0]["audit_id"] == str(alarm.pk)

        call_command("detect_breaches", "--facility", former.name, stdout=StringIO())
        assert send.call_count == 1
        assert _alarms().get() == alarm

        call_command("detect_breaches", *retry_args, stdout=StringIO())
        assert send.call_count == 2
        assert send.call_args.args[0]["audit_id"] == str(alarm.pk)

        call_command("detect_breaches", stdout=StringIO())
        assert send.call_count == 2
        assert _alarms().get() == alarm


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("origin", ["central", "transfer", "staff"])
@pytest.mark.parametrize("wait", [False, True], ids=["before", "during"])
def test_account_move_reports_in_the_new_facility(facility, second_facility, origin, wait, settings):
    settings.BREACH_NOTIFICATION_WEBHOOK_URL = ""
    account = User.objects.create_user(
        username="moving-account",
        role=User.Role.STAFF if origin == "staff" else User.Role.SUPER_ADMIN,
        facility=None if origin == "central" else facility,
    )
    for _ in range(10):
        audit_event(AuditLog.Action.MFA_FAILED, user=account, facility=None)

    ready = Queue()
    proceed = threading.Event()
    lock = breach_detection._lock_finding_accounts

    def observe_lock(findings):
        with connection.cursor() as cursor:
            cursor.execute("SHOW transaction_isolation")
            assert cursor.fetchone() == ("read committed",)
            cursor.execute("SELECT pg_backend_pid()")
            ready.put(cursor.fetchone()[0])
        assert proceed.wait(10)
        return lock(findings)

    def scan():
        try:
            with patch.object(breach_detection, "_lock_finding_accounts", observe_lock):
                breach_detection.run_system_detections(collected={})
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic(), connection.cursor() as cursor:
            assert User.objects.filter(pk=account.pk).update(role=User.Role.STAFF, facility=second_facility) == 1
            result = pool.submit(scan)
            pid = ready.get(timeout=10)
            if wait:
                proceed.set()
                deadline = monotonic() + 10
                while monotonic() < deadline:
                    cursor.execute(
                        "SELECT locktype, pg_backend_pid() FROM pg_locks WHERE pid = %s AND NOT granted "
                        "AND pg_backend_pid() = ANY(pg_blocking_pids(pid))",
                        [pid],
                    )
                    blocked = cursor.fetchone()
                    if blocked:
                        break
                    sleep(0.01)
                else:
                    pytest.fail("The account update never blocked the scanner")
        proceed.set()
        result.result(timeout=10)

    alarms = AuditLog.objects.filter(action=AuditLog.Action.SECURITY_VIOLATION)
    assert list(alarms.values_list("facility_id", "user_id", "detail__kind", "detail__count")) == [
        (second_facility.pk, account.pk, "mfa_failure_burst", 10)
    ]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(("commit_before_count", "expected"), [(True, 11), (False, 10)])
def test_promoted_account_alarm_uses_the_last_count_snapshot(
    rf, staff_user, facility, settings, commit_before_count, expected
):
    from core.signals import audit

    settings.BREACH_NOTIFICATION_WEBHOOK_URL = ""
    for _ in range(10):
        audit_event(AuditLog.Action.LOGIN_FAILED, user=staff_user, facility=facility)
    waiting = threading.Event()
    resume = threading.Event()
    set_scope = audit._set_session_vars
    count = breach_detection._sign_in_burst

    def pause_in_former_facility(scope, is_super_admin=False):
        if scope is not None:
            assert scope == facility and not is_super_admin
            waiting.set()
            assert resume.wait(10)
        return set_scope(scope, is_super_admin=is_super_admin)

    def late_failure():
        try:
            audit.on_user_login_failed(None, {"username": staff_user.username}, rf.post("/login/"))
            assert connection.get_autocommit()
        finally:
            connections.close_all()

    def count_during_promotion(kind, scope, account, now=None):
        if kind != "super_admin_bruteforce":
            return count(kind, scope, account, now)
        if commit_before_count:
            resume.set()
            writer.result(timeout=5)
        burst = count(kind, scope, account, now)
        if commit_before_count:
            return burst
        resume.set()
        writer.result(timeout=5)
        return burst

    with ThreadPoolExecutor(1) as pool, patch.object(audit, "_set_session_vars", pause_in_former_facility):
        writer = pool.submit(late_failure)
        assert waiting.wait(5)
        User.objects.filter(pk=staff_user.pk).update(role=User.Role.SUPER_ADMIN)
        with patch.object(breach_detection, "_sign_in_burst", count_during_promotion):
            run_system_detections()

    assert (
        AuditLog.objects.filter(user=staff_user, facility=facility, action=AuditLog.Action.LOGIN_FAILED).count() == 11
    )
    alarm = AuditLog.objects.get(user=staff_user, detail__kind="super_admin_bruteforce", facility=None)
    assert alarm.detail["count"] == expected
