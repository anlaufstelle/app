"""Authentication alarm contracts for known system administrators."""

from io import StringIO
from unittest.mock import patch

import pytest
from django.core.management import CommandError, call_command
from django.test import override_settings

from core.models import AuditLog, User
from core.services.audit import audit_event
from core.services.security import is_locked

pytestmark = pytest.mark.django_db


def _system_user(username):
    return User.objects.create_user(username=username, password="valid-password", role=User.Role.SUPER_ADMIN)


@override_settings(RATELIMIT_ENABLE=False)
def test_failed_login_threshold_records_one_alarm_without_locking(client, super_admin_user):
    for attempt in range(12):
        response = client.post("/login/", {"username": super_admin_user.username, "password": "wrong"})
        assert response.status_code == 200
        alarms = AuditLog.objects.filter(user=super_admin_user, action=AuditLog.Action.SECURITY_VIOLATION)
        assert alarms.count() == (0 if attempt < 9 else 1)
    alarm = alarms.get()
    assert alarm.facility_id is None
    assert alarm.detail["reason"] == "super_admin_bruteforce"
    assert alarm.detail["count"] == 10
    assert is_locked(super_admin_user) is False
    assert client.post("/login/", {"username": super_admin_user.username, "password": "testpass123"}).status_code == 302


def test_scan_detects_each_known_facility_less_account_and_deduplicates(super_admin_user):
    other = _system_user("other-system-admin")
    for user in (super_admin_user, other):
        for _ in range(10):
            audit_event(AuditLog.Action.LOGIN_FAILED, user=user, facility=None)
    output = StringIO()
    with patch("core.management.commands.detect_breaches._has_rls_bypass_context", return_value=True):
        call_command("detect_breaches", stdout=output)
        call_command("detect_breaches", stdout=output)
    alarms = AuditLog.objects.filter(action=AuditLog.Action.SECURITY_VIOLATION, detail__reason="super_admin_bruteforce")
    assert set(alarms.values_list("user_id", flat=True)) == {super_admin_user.pk, other.pk}
    assert alarms.count() == 2
    assert "super_admin_bruteforce" in output.getvalue()


@pytest.mark.parametrize("first_attempt_succeeds", [True, False])
@override_settings(RATELIMIT_ENABLE=False, BREACH_NOTIFICATION_WEBHOOK_URL="https://webhook.example.org/")
# The system scan sends its webhooks after the commit of the transaction
# around it (Refs #3316); like the cron command, the test runs without one.
@pytest.mark.django_db(transaction=True)
def test_full_scan_delivers_existing_login_alarm(client, super_admin_user, first_attempt_succeeds):
    service = "core.services.compliance.breach_detection"
    with patch(f"{service}._post_webhook", side_effect=[first_attempt_succeeds, True]) as send:
        for _ in range(10):
            client.post("/login/", {"username": super_admin_user.username, "password": "wrong"})

        alarms = AuditLog.objects.filter(action=AuditLog.Action.SECURITY_VIOLATION, user=super_admin_user)
        alarm = alarms.get()
        send.assert_not_called()

        with (
            patch("core.management.commands.detect_breaches._has_rls_bypass_context", return_value=True),
            patch(f"{service}.detect_super_admin_login_bursts", return_value=[]),
        ):
            if not first_attempt_succeeds:
                with pytest.raises(CommandError, match="Breach webhook delivery failed"):
                    call_command("detect_breaches", stdout=StringIO())
            call_command("detect_breaches", stdout=StringIO())
            call_command("detect_breaches", stdout=StringIO())

        assert alarms.get().pk == alarm.pk
        assert send.call_count == (1 if first_attempt_succeeds else 2)
        assert all(call.args[0]["audit_id"] == str(alarm.pk) for call in send.call_args_list)


@override_settings(RATELIMIT_ENABLE=False)
def test_system_account_failures_past_the_threshold_get_the_ordinary_answer(client, super_admin_user):
    """A distinct answer past the alarm threshold would name the break-glass account."""
    with patch("time.sleep", side_effect=AssertionError("Workers must not sleep")):
        for _ in range(15):
            response = client.post("/login/", {"username": super_admin_user.username, "password": "wrong"})
            assert response.status_code == 200
            assert "Retry-After" not in response
        assert (
            client.post("/login/", {"username": super_admin_user.username, "password": "testpass123"}).status_code
            == 302
        )


def _tenth_failed_login(client, username):
    # One source address per attempt keeps the IP limit out of the way, as a
    # caller with several addresses would; the username limit stays active.
    for attempt in range(10):
        response = client.post(
            "/login/", {"username": username, "password": "wrong"}, REMOTE_ADDR=f"10.40.40.{attempt + 1}"
        )
    return response


def test_tenth_failure_does_not_tell_the_system_account_apart(client, super_admin_user, staff_user, ratelimit_enabled):
    """System account, ordinary account and unknown name get the same answer."""
    answers = {
        name: _tenth_failed_login(client, name)
        for name in (super_admin_user.username, staff_user.username, "nobody-with-this-name")
    }

    for name, response in answers.items():
        assert response.status_code == 200, name
        assert "Retry-After" not in response, name
        assert response.templates[0].name == "auth/login.html", name
    header_names = {name: sorted(response.headers) for name, response in answers.items()}
    assert len({tuple(names) for names in header_names.values()}) == 1, header_names
    errors = {name: response.context["form"].non_field_errors() for name, response in answers.items()}
    assert len(set(map(tuple, errors.values()))) == 1, errors
    assert next(iter(errors.values())), errors

    # The alarm and the failed-login trail stay; the answer is no rejection.
    alarm = AuditLog.objects.get(user=super_admin_user, action=AuditLog.Action.SECURITY_VIOLATION)
    assert alarm.detail["reason"] == "super_admin_bruteforce"
    assert AuditLog.objects.filter(user=super_admin_user, action=AuditLog.Action.LOGIN_FAILED).count() == 10
    assert not AuditLog.objects.filter(action=AuditLog.Action.RATE_LIMITED).exists()


@pytest.mark.django_db(transaction=True)
def test_concurrent_failed_logins_do_not_deadlock_alarm_and_audit_foreign_key(rf, super_admin_user):
    """Both authentication requests must finish while their audit writes overlap."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from django.contrib.auth import authenticate
    from django.db import connection, connections

    for _ in range(9):
        audit_event(AuditLog.Action.LOGIN_FAILED, user=super_admin_user, facility=None)
    alarm_started = Event()
    second_insert_started = Event()
    first_inserted = False

    def overlap_alarm(execute, sql, params, many, context):
        nonlocal first_inserted
        if sql.startswith('INSERT INTO "core_auditlog"'):
            first_inserted = True
        # Let the second failure take the chain just before the alarm does.
        if first_inserted and "pg_advisory_xact_lock(" in sql:
            alarm_started.set()
            assert second_insert_started.wait(5)
        return execute(sql, params, many, context)

    def signal_insert(execute, sql, params, many, context):
        if sql.startswith('INSERT INTO "core_auditlog"'):
            second_insert_started.set()
        return execute(sql, params, many, context)

    def failed_login(*, second=False):
        try:
            with connection.cursor() as cursor:
                cursor.execute("SET lock_timeout = '3s'")
            http_request = rf.post("/login/")
            with connection.execute_wrapper(signal_insert if second else overlap_alarm):
                return authenticate(http_request, username=super_admin_user.username, password="wrong")
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as workers:
        first = workers.submit(failed_login)
        assert alarm_started.wait(5)
        second = workers.submit(failed_login, second=True)
        assert first.result(timeout=8) is None
        assert second.result(timeout=8) is None
    assert AuditLog.objects.filter(action=AuditLog.Action.SECURITY_VIOLATION, user=super_admin_user).count() == 1
    assert AuditLog.objects.filter(action=AuditLog.Action.LOGIN_FAILED, user=super_admin_user).count() == 11
    rows = AuditLog.objects.filter(user=super_admin_user, facility=None)
    alarm = rows.get(action=AuditLog.Action.SECURITY_VIOLATION, detail__kind="super_admin_bruteforce")
    preceding = rows.filter(action=AuditLog.Action.LOGIN_FAILED, timestamp__lt=alarm.timestamp).order_by("timestamp")
    assert preceding.count() == 11
    assert alarm.prev_hash and alarm.prev_hash == preceding.last().entry_hash
    assert alarm.detail["count"] == preceding.count()
