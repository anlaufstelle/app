"""Role-based login audit and facility-facing account names under RLS (Refs #3316)."""

import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from functools import partial
from unittest.mock import PropertyMock, patch

import pytest
from django.db import OperationalError, connection, connections, transaction
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from django_otp.oath import totp as oath_totp
from django_otp.plugins.otp_totp.models import TOTPDevice
from django_otp_webauthn.models import WebAuthnCredential

from core.models import AuditLog, EncryptedTOTPDevice, Event, KnowledgeArticle, User
from core.services.audit import audit_event
from core.services.compliance import breach_detection
from core.services.compliance.breach_detection import run_all_detections, run_system_detections
from core.services.extended_list_tables import EXTENDED_LISTS
from core.services.knowledge import save_article
from core.services.security import LOCKOUT_THRESHOLD, is_locked, unlock
from tests.test_rls_functional import as_rls_role, rls_test_role  # noqa: F401

pytestmark = pytest.mark.django_db
A = AuditLog.Action


@pytest.fixture(params=[True, False], ids=["assigned", "unassigned"])
def system_account(request, facility):
    return User.objects.create_user(
        username="private-system-name",
        display_name="Aardvark",
        role=User.Role.SUPER_ADMIN,
        password="test-password",
        facility=facility if request.param else None,
    )


def test_login_logout_and_facility_isolation(
    client,
    system_account,
    admin_user,
    second_facility_user,
    rls_test_role,  # noqa: F811
):
    with as_rls_role(rls_test_role, facility_id=""):
        for account in (admin_user, second_facility_user):
            assert client.post("/login/", {"username": account.username, "password": "wrong"}).status_code == 200
        assert (
            client.post("/login/", {"username": system_account.username, "password": "test-password"}).status_code
            == 302
        )
        assert client.post("/logout/").status_code == 302
    entries = AuditLog.objects.filter(user=system_account)
    assert list(entries.order_by("timestamp").values_list("action", "facility_id")) == [
        (A.LOGIN, None),
        (A.LOGOUT, None),
    ]
    for account in (admin_user, second_facility_user):
        with as_rls_role(rls_test_role, facility_id=account.facility_id):
            assert not entries.exists()
            assert AuditLog.objects.filter(action=A.LOGIN_FAILED).get().user_id == account.pk


def _assert_only_in_system_chain(entries, expected, facilities, rls_test_role):  # noqa: F811
    assert list(entries.order_by("timestamp").values_list("action", "facility_id")) == [
        (action, None) for action in expected
    ]
    for scope in facilities:
        with as_rls_role(rls_test_role, facility_id=scope.pk) as cursor:
            # A later facility request starts without the system flag.
            cursor.execute("SELECT set_config('app.is_super_admin', '', false)")
            assert not entries.exists()


def test_key_fetch_between_login_and_logout_stays_global(
    client,
    system_account,
    facility,
    second_facility,
    rls_test_role,  # noqa: F811
):
    with as_rls_role(rls_test_role, facility_id=""):
        login = client.post("/login/", {"username": system_account.username, "password": "test-password"})
        assert login.status_code == 302
        assert client.post(reverse("offline_key_salt")).status_code == 200
        assert client.post("/logout/").status_code == 302
    _assert_only_in_system_chain(
        AuditLog.objects.filter(user=system_account),
        [A.LOGIN, A.OFFLINE_KEY_FETCH, A.LOGOUT],
        (facility, second_facility),
        rls_test_role,
    )


def _totp_code(device):
    token = oath_totp(device.bin_key, step=device.step, t0=device.t0, digits=device.digits)
    return f"{token:0{device.digits}d}"


@override_settings(RATELIMIT_ENABLE=False, SUDO_MODE_ENABLED=True)
def test_reauthentication_and_second_factor_changes_stay_global(
    client,
    system_account,
    facility,
    second_facility,
    rls_test_role,  # noqa: F811
):
    client.force_login(system_account)
    session = client.session
    session["mfa_verified"] = True
    session.save()
    with as_rls_role(rls_test_role):
        refused = client.post(reverse("sudo_mode"), {"password": "wrong", "next": "/"})
        assert refused.status_code == 403
        assert refused.context["password_error"]
        assert client.post(reverse("sudo_mode"), {"password": "test-password", "next": "/"}).status_code == 302
        assert client.post(reverse("mfa_backup_codes_regenerate")).status_code == 302
        assert client.post(reverse("mfa_setup"), {"token": ""}).status_code == 200
        pending = EncryptedTOTPDevice.objects.get(user=system_account, confirmed=False)
        assert client.post(reverse("mfa_setup"), {"token": _totp_code(pending)}).url == reverse("mfa_backup_codes")
        assert client.post(reverse("mfa_backup_codes"), {"confirm_saved": "1"}).status_code == 302
    pending.refresh_from_db()
    assert pending.confirmed
    for key in (b"first", b"second"):
        WebAuthnCredential.objects.create(
            user=system_account,
            name="Key",
            confirmed=True,
            credential_id=key,
            public_key=b"public-key",
            aaguid="00000000-0000-0000-0000-000000000000",
        )
    removed, kept = (WebAuthnCredential.objects.get(credential_id=key) for key in (b"first", b"second"))
    with as_rls_role(rls_test_role):
        deleted = client.post(reverse("mfa_passkey_delete", args=[removed.pk]))
    assert (deleted.status_code, deleted.url) == (302, reverse("mfa_settings"))
    # Only the named passkey is gone before the second factor is switched off.
    assert list(WebAuthnCredential.objects.filter(user=system_account)) == [kept]
    assert EncryptedTOTPDevice.objects.filter(user=system_account, confirmed=True).exists()
    with as_rls_role(rls_test_role):
        with patch.object(User, "is_mfa_enforced", new_callable=PropertyMock, return_value=False):
            disabled = client.post(reverse("mfa_disable"))
    assert (disabled.status_code, disabled.url) == (302, reverse("mfa_settings"))
    assert not WebAuthnCredential.objects.filter(user=system_account).exists()
    assert not EncryptedTOTPDevice.objects.filter(user=system_account).exists()
    _assert_only_in_system_chain(
        AuditLog.objects.filter(user=system_account).exclude(action=A.LOGIN),
        [
            A.SUDO_MODE_FAILED,
            A.SUDO_MODE_ENTERED,
            A.MFA_BACKUP_REGENERATE_DENIED,
            A.BACKUP_CODES_GENERATED,
            A.MFA_ENABLED,
            A.WEBAUTHN_REMOVED,
            A.MFA_DISABLED,
        ],
        (facility, second_facility),
        rls_test_role,
    )


@pytest.mark.parametrize("promoted", [False, True], ids=["assigned", "promoted"])
def test_throttled_reauthentication_stays_global(
    client,
    promoted,
    facility,
    second_facility,
    ratelimit_enabled,
    rls_test_role,  # noqa: F811
):
    account = User.objects.create_user(
        username="private-throttled-name",
        role=User.Role.STAFF if promoted else User.Role.SUPER_ADMIN,
        password="test-password",
        facility=facility,
    )
    if promoted:
        account.role = User.Role.SUPER_ADMIN
        account._audit_actor = User.objects.create_user(username="role-actor", role=User.Role.SUPER_ADMIN)
        account.save()
    client.force_login(account)
    with as_rls_role(rls_test_role):
        statuses = [client.post(reverse("sudo_mode"), {"password": "wrong", "next": "/"}).status_code for _ in range(6)]
    assert statuses == [403] * 5 + [429]
    _assert_only_in_system_chain(
        AuditLog.objects.filter(user=account, action=A.RATE_LIMITED),
        [A.RATE_LIMITED],
        (facility, second_facility),
        rls_test_role,
    )


@override_settings(RATELIMIT_ENABLE=False)
def test_password_reset_request_stays_global(
    client,
    system_account,
    facility,
    second_facility,
    rls_test_role,  # noqa: F811
):
    User.objects.filter(pk=system_account.pk).update(email="system@example.org")
    with as_rls_role(rls_test_role, facility_id=""):
        assert client.post(reverse("password_reset"), {"email": "system@example.org"}).status_code == 302
    _assert_only_in_system_chain(
        AuditLog.objects.filter(user=system_account),
        [A.PASSWORD_RESET_REQUESTED],
        (facility, second_facility),
        rls_test_role,
    )


@override_settings(RATELIMIT_ENABLE=False, BREACH_NOTIFICATION_WEBHOOK_URL="https://webhook.example.org/")
def test_immediate_alarm_and_delivery_stay_global(
    client,
    system_account,
    admin_user,
    second_facility,
    django_capture_on_commit_callbacks,
    rls_test_role,  # noqa: F811
):
    logs = AuditLog.objects.filter(user=system_account)
    alarms = logs.filter(action=A.SECURITY_VIOLATION)
    with patch("core.services.compliance.breach_detection._post_webhook", return_value=True) as send:
        for attempt in range(1, LOCKOUT_THRESHOLD + 2):
            with as_rls_role(rls_test_role, facility_id="") as cursor:
                response = client.post("/login/", {"username": system_account.username, "password": "wrong"})
                assert response.status_code == 200
                assert "Retry-After" not in response
                cursor.execute("SELECT current_setting('app.is_super_admin', true)")
                assert cursor.fetchone()[0] != "true"
            assert alarms.count() == int(attempt >= LOCKOUT_THRESHOLD)
        send.assert_not_called()
        alarm = alarms.get()
        assert alarm.detail["reason"] == "super_admin_bruteforce"
        assert alarm.detail["count"] == LOCKOUT_THRESHOLD
        assert alarm.facility_id is None
        assert logs.filter(action=A.LOGIN_FAILED, facility=None).count() == LOCKOUT_THRESHOLD + 1
        assert not is_locked(system_account)
        assert unlock(system_account, admin_user) is None
        with as_rls_role(rls_test_role, facility_id=""):
            # Each scan sends after its commit (Refs #3316); the test's
            # transaction stands in for that commit.
            for _ in range(2):
                with django_capture_on_commit_callbacks(execute=True):
                    assert run_system_detections() == []
        send.assert_called_once()
        payload = send.call_args.args[0]
        assert payload["audit_id"] == str(alarm.pk)
        assert payload["user_id"] == system_account.pk
        assert payload["facility"] is None
    for facility in (admin_user.facility, second_facility):
        with as_rls_role(rls_test_role, facility_id=facility.pk):
            assert not logs.exists()


def test_scheduled_scan_attributes_only_global_system_failures(
    system_account,
    staff_user,
    second_facility_user,
    rls_test_role,  # noqa: F811
):
    for account in (system_account, staff_user, second_facility_user):
        for _ in range(LOCKOUT_THRESHOLD):
            audit_event(A.LOGIN_FAILED, user=account, facility=None if account.is_super_admin else account.facility)
    with as_rls_role(rls_test_role, facility_id=staff_user.facility_id):
        (alarm,) = run_system_detections()
        assert alarm.user_id == system_account.pk
        assert alarm.facility_id is None
        assert alarm.detail["reason"] == "super_admin_bruteforce"
        assert run_system_detections() == []
        assert not AuditLog.objects.filter(pk=alarm.pk).exists()


def test_second_factor_failure_is_global(client, system_account, rls_test_role):  # noqa: F811
    TOTPDevice.objects.create(user=system_account, name="test", confirmed=True)
    client.force_login(system_account)
    with as_rls_role(rls_test_role):
        assert client.post("/mfa/verify/", {"token": "invalid"}).status_code == 200
    assert AuditLog.objects.get(action=A.MFA_FAILED, user=system_account).facility_id is None


def _backdate(entries, **delta):
    with connection.cursor() as cursor:
        cursor.execute("ALTER TABLE core_auditlog DISABLE TRIGGER auditlog_immutable")
        try:
            cursor.execute(
                "UPDATE core_auditlog SET timestamp = %s WHERE id = ANY(%s::uuid[])",
                [timezone.now() - timedelta(**delta), [str(entry.pk) for entry in entries]],
            )
        finally:
            cursor.execute("ALTER TABLE core_auditlog ENABLE ALWAYS TRIGGER auditlog_immutable")


def _assert_central_alarms(system_account, expected, facilities, rls_test_role):  # noqa: F811
    with as_rls_role(rls_test_role, facility_id=""):
        alarms = run_system_detections()
        assert sorted((alarm.detail["kind"], alarm.detail["count"]) for alarm in alarms) == sorted(expected)
        assert {(alarm.user_id, alarm.facility_id) for alarm in alarms} == {(system_account.pk, None)}
        assert run_system_detections() == []
    for scope in facilities:
        with as_rls_role(rls_test_role, facility_id=scope.pk) as cursor:
            cursor.execute("SELECT set_config('app.is_super_admin', '', false)")
            assert run_all_detections(scope) == []
            assert not AuditLog.objects.filter(action=A.SECURITY_VIOLATION).exists()


def test_second_factor_failures_alarm_centrally(
    system_account,
    facility,
    second_facility,
    rls_test_role,  # noqa: F811
):
    for index in range(10):
        # Both second-factor methods count towards one signature.
        audit_event(A.MFA_FAILED if index % 2 else A.WEBAUTHN_FAILED, user=system_account, facility=None)
        if index == 8:
            with as_rls_role(rls_test_role, facility_id=""):
                assert run_system_detections() == []
    _assert_central_alarms(system_account, [("mfa_failure_burst", 10)], (facility, second_facility), rls_test_role)


@pytest.mark.django_db(transaction=True)
@override_settings(BREACH_DISTRIBUTED_LOGIN_IP_THRESHOLD=3)
def test_slow_and_distributed_password_guessing_alarm_centrally(
    system_account,
    facility,
    second_facility,
    rls_test_role,  # noqa: F811
):
    slow = [audit_event(A.LOGIN_FAILED, user=system_account, facility=None, ip_address="192.0.2.1") for _ in range(60)]
    _backdate(slow, hours=2)
    for index in range(3):
        audit_event(A.LOGIN_FAILED, user=system_account, facility=None, ip_address=f"198.51.100.{index}")
    _assert_central_alarms(
        system_account,
        [("failed_login_burst", 63), ("distributed_login_attack", 3)],
        (facility, second_facility),
        rls_test_role,
    )


def _earlier_release_rows(action, count, facility, promoted):
    """Rows as the previous release wrote them: in the chain of the account's facility."""
    account = User.objects.create_user(
        username="private-earlier-name",
        role=User.Role.STAFF if promoted else User.Role.SUPER_ADMIN,
        facility=facility,
    )
    for _ in range(count):
        audit_event(action, user=account, facility=facility)
    if promoted:
        account.role = User.Role.SUPER_ADMIN
        account._audit_actor = User.objects.create_user(username="role-actor", role=User.Role.SUPER_ADMIN)
        account.save()
    return account


SIGN_IN_BURSTS = [
    pytest.param(A.LOGIN_FAILED, 20, "failed_login_burst", id="password"),
    pytest.param(A.MFA_FAILED, 10, "mfa_failure_burst", id="second-factor"),
]
# Recent password failures of a system account also raise the account alarm,
# wherever they were written (Refs #3316).
ACCOUNT_ALARM = {A.LOGIN_FAILED: ["super_admin_bruteforce"], A.MFA_FAILED: []}


@pytest.mark.parametrize("promoted", [False, True], ids=["assigned", "promoted"])
@pytest.mark.parametrize(("action", "count", "kind"), SIGN_IN_BURSTS)
@override_settings(BREACH_NOTIFICATION_WEBHOOK_URL="https://webhook.example.org/")
def test_scan_reports_earlier_facility_rows_of_a_system_account_centrally(
    promoted,
    action,
    count,
    kind,
    facility,
    second_facility,
    staff_user,
    second_facility_user,
    django_capture_on_commit_callbacks,
    rls_test_role,  # noqa: F811
):
    account = _earlier_release_rows(action, count, facility, promoted)
    # A burst against a member of each facility still warns that facility.
    for member in (staff_user, second_facility_user):
        for _ in range(count):
            audit_event(action, user=member, facility=member.facility)
    with patch("core.services.compliance.breach_detection._post_webhook", return_value=True) as send:
        for scope, member in ((facility, staff_user), (second_facility, second_facility_user)):
            with as_rls_role(rls_test_role, facility_id=scope.pk) as cursor:
                cursor.execute("SELECT set_config('app.is_super_admin', '', false)")
                with django_capture_on_commit_callbacks(execute=True):
                    warnings = run_all_detections(scope)
                assert [(entry.detail["kind"], entry.user_id, entry.facility_id) for entry in warnings] == [
                    (kind, member.pk, scope.pk)
                ]
                assert not AuditLog.objects.filter(action=A.SECURITY_VIOLATION, user=account).exists()
        with as_rls_role(rls_test_role, facility_id=""):
            # Each scan sends after its commit (Refs #3316); the test's
            # transaction stands in for that commit.
            with django_capture_on_commit_callbacks(execute=True):
                central = run_system_detections()
            with django_capture_on_commit_callbacks(execute=True):
                assert run_system_detections() == []
        assert sorted((entry.detail["kind"], entry.detail["count"]) for entry in central) == sorted(
            [(kind, count)] + [(alarm, count) for alarm in ACCOUNT_ALARM[action]]
        )
        assert {(entry.user_id, entry.facility_id, entry.target_type) for entry in central} == {
            (account.pk, None, "System")
        }
        sent = [(call.args[0]["facility"], call.args[0]["user_id"]) for call in send.call_args_list]
    assert sorted(sent, key=str) == sorted(
        [(facility.name, staff_user.pk), (second_facility.name, second_facility_user.pk)]
        + [(None, account.pk)] * len(central),
        key=str,
    )
    # The earlier rows stay where they were written.
    assert AuditLog.objects.filter(user=account, action=action, facility=facility).count() == count


@pytest.mark.django_db(transaction=True)
@override_settings(BREACH_DISTRIBUTED_LOGIN_IP_THRESHOLD=3)
@pytest.mark.parametrize("promoted", [False, True], ids=["assigned", "promoted"])
def test_distributed_guessing_on_earlier_facility_rows_alarms_centrally(
    promoted,
    facility,
    second_facility,
    rls_test_role,  # noqa: F811
):
    account = _earlier_release_rows(A.LOGIN, 0, facility, promoted)
    for index in range(3):
        audit_event(A.LOGIN_FAILED, user=account, facility=facility, ip_address=f"198.51.100.{index}")
    _assert_central_alarms(account, [("distributed_login_attack", 3)], (facility, second_facility), rls_test_role)


@pytest.mark.parametrize("promoted", [False, True], ids=["assigned", "promoted"])
@pytest.mark.parametrize(("action", "count", "kind"), SIGN_IN_BURSTS)
def test_scan_does_not_repeat_a_warning_an_earlier_release_raised(
    promoted,
    action,
    count,
    kind,
    facility,
    second_facility,
    rls_test_role,  # noqa: F811
):
    account = _earlier_release_rows(action, count, facility, promoted)
    other = User.objects.create_user(username="other-system-name", role=User.Role.SUPER_ADMIN, facility=facility)
    for _ in range(count):
        audit_event(action, user=other, facility=facility)
    # The earlier release warned the facility about this account, not about the other one.
    earlier = audit_event(A.SECURITY_VIOLATION, user=account, facility=facility, detail={"kind": kind})
    with as_rls_role(rls_test_role, facility_id=""):
        central = run_system_detections()
    # The facility's warning is not repeated; the account alarm has no earlier counterpart.
    assert sorted((entry.detail["kind"], entry.user_id, entry.facility_id) for entry in central) == sorted(
        [(kind, other.pk, None)]
        + [(alarm, user.pk, None) for alarm in ACCOUNT_ALARM[action] for user in (account, other)]
    )
    assert [
        entry
        for entry in AuditLog.objects.filter(action=A.SECURITY_VIOLATION, user=account)
        if entry.detail["kind"] == kind
    ] == [earlier]
    for scope in (facility, second_facility):
        with as_rls_role(rls_test_role, facility_id=scope.pk) as cursor:
            cursor.execute("SELECT set_config('app.is_super_admin', '', false)")
            assert run_all_detections(scope) == []


@pytest.mark.parametrize("promoted", [False, True], ids=["assigned", "promoted"])
@override_settings(RATELIMIT_ENABLE=False)
def test_immediate_alarm_counts_earlier_facility_failures(
    promoted,
    client,
    facility,
    second_facility,
    rls_test_role,  # noqa: F811
):
    """Nine failures still in the facility chain and one central failure raise one alarm."""
    account = _earlier_release_rows(A.LOGIN_FAILED, LOCKOUT_THRESHOLD - 1, facility, promoted)
    alarms = AuditLog.objects.filter(action=A.SECURITY_VIOLATION, user=account)
    with as_rls_role(rls_test_role, facility_id=""):
        response = client.post("/login/", {"username": account.username, "password": "wrong"})
    assert response.status_code == 200
    assert AuditLog.objects.filter(user=account, action=A.LOGIN_FAILED, facility=None).count() == 1
    alarm = alarms.get()
    assert (alarm.detail["reason"], alarm.detail["count"]) == ("super_admin_bruteforce", LOCKOUT_THRESHOLD)
    assert (alarm.facility_id, alarm.target_type) == (None, "System")
    with as_rls_role(rls_test_role, facility_id=""):
        assert run_system_detections() == []
    for scope in (facility, second_facility):
        with as_rls_role(rls_test_role, facility_id=scope.pk) as cursor:
            cursor.execute("SELECT set_config('app.is_super_admin', '', false)")
            assert run_all_detections(scope) == []
    assert list(alarms) == [alarm]


@pytest.mark.parametrize("promoted", [False, True], ids=["assigned", "promoted"])
def test_scan_counts_earlier_facility_failures_for_the_account_alarm(
    promoted,
    facility,
    rls_test_role,  # noqa: F811
):
    account = _earlier_release_rows(A.LOGIN_FAILED, LOCKOUT_THRESHOLD - 1, facility, promoted)
    audit_event(A.LOGIN_FAILED, user=account, facility=None)
    with as_rls_role(rls_test_role, facility_id=""):
        (alarm,) = run_system_detections()
        assert run_system_detections() == []
    assert (alarm.detail["reason"], alarm.detail["count"]) == ("super_admin_bruteforce", LOCKOUT_THRESHOLD)
    assert (alarm.user_id, alarm.facility_id) == (account.pk, None)


def test_mass_export_of_a_system_account_still_warns_the_facility(facility, rls_test_role):  # noqa: F811
    account = _earlier_release_rows(A.EXPORT, 10, facility, promoted=False)
    with as_rls_role(rls_test_role, facility_id=facility.pk):
        (warning,) = run_all_detections(facility)
    assert (warning.detail["kind"], warning.user_id, warning.facility_id) == ("mass_export", account.pk, facility.pk)


@pytest.mark.django_db(transaction=True)
def test_scan_and_immediate_alarm_report_once(system_account):
    """The scan meets the immediate alarm at its decision and waits for the account lock (Refs #3316).

    The immediate alarm stops at the duplicate check both paths use, holding
    the account lock. Only then the scan starts; before it waits for that
    lock it probes it without waiting, which proves that the two
    transactions overlap. The immediate alarm continues after the probe.
    """
    for _ in range(LOCKOUT_THRESHOLD):
        audit_event(A.LOGIN_FAILED, user=system_account, facility=None)
    at_the_decision = threading.Event()
    probed = threading.Event()
    observed: dict[str, object] = {}
    original_check = breach_detection._sign_in_alarm_exists
    original_lock = breach_detection._lock_finding_accounts

    def check_while_the_scan_arrives(kind, user_id):
        reported = original_check(kind, user_id)
        if not at_the_decision.is_set():
            at_the_decision.set()
            observed["scan_arrived"] = probed.wait(timeout=30)
        return reported

    def probe_before_locking(findings):
        if at_the_decision.is_set() and not probed.is_set():
            try:
                with transaction.atomic(), connection.cursor() as cursor:
                    cursor.execute(
                        "SELECT id FROM core_user WHERE id = %s FOR NO KEY UPDATE NOWAIT", [system_account.pk]
                    )
                observed["scan_found_the_account_locked"] = False
            except OperationalError as exc:
                assert exc.__cause__.sqlstate == "55P03"
                observed["scan_found_the_account_locked"] = True
            probed.set()
        return original_lock(findings)

    def isolated(call):
        try:
            with connection.cursor() as cursor:
                cursor.execute("SET lock_timeout = '8s'")
            return call()
        finally:
            connections.close_all()

    with (
        patch.object(breach_detection, "_sign_in_alarm_exists", side_effect=check_while_the_scan_arrives),
        patch.object(breach_detection, "_lock_finding_accounts", side_effect=probe_before_locking),
        ThreadPoolExecutor(max_workers=2) as workers,
    ):
        immediate = workers.submit(isolated, partial(breach_detection.record_super_admin_login_alarm, system_account))
        assert at_the_decision.wait(timeout=30)
        scan = workers.submit(isolated, run_system_detections)
        immediate.result(timeout=15)
        assert scan.result(timeout=15) == []
    assert observed == {"scan_arrived": True, "scan_found_the_account_locked": True}
    alarms = AuditLog.objects.filter(action=A.SECURITY_VIOLATION, user=system_account)
    assert list(alarms.values_list("facility_id", flat=True)) == [None]


def test_facility_admin_does_not_get_system_accounts_or_system_audit(
    client,
    system_account,
    admin_user,
    staff_user,
    second_facility_user,
    rls_test_role,  # noqa: F811
):
    client.force_login(system_account)
    with as_rls_role(rls_test_role):
        assert system_account.username in client.get("/system/audit/").content.decode()
    client.force_login(admin_user)
    with as_rls_role(rls_test_role):
        assert client.get("/system/audit/").status_code == 403
        assert client.get(reverse("core:user_access_update", args=[system_account.pk])).status_code == 404
        for url in ("/audit/", "/admin-mgmt/core/user/", reverse("core:user_access_list")):
            page = client.get(url)
            assert page.status_code == 200
            html = page.content.decode()
            assert staff_user.username in html
            assert second_facility_user.username not in html
            assert system_account.username not in html
            assert str(system_account) not in html
        assert client.get(f"/admin-mgmt/core/user/{system_account.pk}/change/").status_code in (302, 404)
        choices = EXTENDED_LISTS["audit"].filters["user"]
        assert choices.normalize(str(system_account.pk), admin_user.facility, admin_user) == ""


@pytest.mark.parametrize("direction", ["", "-"])
def test_hidden_creator_is_unsortable_and_absent_from_choices(
    client,
    facility,
    system_account,
    staff_user,
    second_facility_user,
    doc_type_contact,
    direction,
    rls_test_role,  # noqa: F811
):
    visible, hidden = (
        Event.objects.create(
            facility=facility, document_type=doc_type_contact, created_by=account, occurred_at=timezone.now()
        )
        for account in (staff_user, system_account)
    )
    client.force_login(staff_user)
    with as_rls_role(rls_test_role):
        page = client.get("/events/", {"sort": direction + "own:base:created_by"})
        assert page.status_code == 200
        assert [event.pk for event in page.context["events"]] == [visible.pk, hidden.pk]
        html = page.content.decode()
        assert str(system_account) not in html
        assert system_account.username not in html
        assert second_facility_user.username not in html
        assert "Nicht verfügbar" in html


def test_article_statistics_keep_counts_and_hide_system_names(
    client,
    facility,
    system_account,
    lead_user,
    second_facility_user,
    rls_test_role,  # noqa: F811
):
    for creator in (system_account, lead_user, second_facility_user):
        article = save_article(
            facility,
            lead_user,
            {"artikel-titel": "Manual", "artikel-kategorie": "checklisten", "artikel-inhalt": "Text"},
            publish=True,
        )
        KnowledgeArticle.objects.filter(pk=article.pk).update(created_by=creator)
    client.force_login(lead_user)
    with as_rls_role(rls_test_role):
        page = client.get(reverse("core:knowledge_statistic"))
        assert page.status_code == 200
        authors = page.context["statistic"]["by_author"]
        assert [(row.label, row.articles) for row in authors] == [(str(lead_user), 1), ("—", 2)]
        assert str(system_account) not in page.content.decode()


def _demoted_account(facility, action, central, *, username="private-demoted-name"):
    """A system account writes *central* rows to the system chain and is then demoted."""
    account = User.objects.create_user(username=username, role=User.Role.SUPER_ADMIN, facility=facility)
    rows = [audit_event(action, user=account, facility=None) for _ in range(central)]
    User.objects.filter(pk=account.pk).update(role=User.Role.STAFF)
    return account, rows


def _warnings(entries):
    return [(entry.detail["kind"], entry.detail["count"], entry.user_id, entry.facility_id) for entry in entries]


@pytest.mark.parametrize(("action", "count", "kind"), SIGN_IN_BURSTS)
def test_central_failures_of_a_demoted_account_warn_its_facility(action, count, kind, facility, second_facility):
    """Refs #3316: once demoted, the account's facility counts the rows it wrote centrally."""
    account, _ = _demoted_account(facility, action, count)

    assert run_system_detections() == []
    assert _warnings(run_all_detections(second_facility)) == []
    assert _warnings(run_all_detections(facility)) == [(kind, count, account.pk, facility.pk)]
    assert run_all_detections(facility) == []
    assert run_system_detections() == []


def test_single_facility_scan_counts_central_failures_under_rls(
    facility,
    second_facility,
    rls_test_role,  # noqa: F811
):
    account, _ = _demoted_account(facility, A.MFA_FAILED, 6)
    for _ in range(4):
        audit_event(A.MFA_FAILED, user=account, facility=facility)
    rows = AuditLog.objects.filter(user=account, action=A.MFA_FAILED)
    assert rows.filter(facility=None).count() == 6
    with as_rls_role(rls_test_role, facility_id=second_facility.pk) as cursor:
        cursor.execute("SELECT set_config('app.is_super_admin', '', false)")
        assert rows.count() == 0
        assert run_all_detections(second_facility) == []
    with as_rls_role(rls_test_role, facility_id=facility.pk):
        assert rows.count() == 4
        assert _warnings(run_all_detections(facility)) == [("mfa_failure_burst", 10, account.pk, facility.pk)]
        assert rows.count() == 4
        assert run_system_detections() == []
    assert run_all_detections(facility) == []


@pytest.mark.django_db(transaction=True)
def test_central_and_facility_failures_of_a_demoted_account_count_together(facility):
    """Rows from before and after the demotion form one burst, in the short and the long window."""
    account, _ = _demoted_account(facility, A.MFA_FAILED, 6)
    for _ in range(4):
        audit_event(A.MFA_FAILED, user=account, facility=facility)
    assert _warnings(run_all_detections(facility)) == [("mfa_failure_burst", 10, account.pk, facility.pk)]

    slow, central = _demoted_account(facility, A.MFA_FAILED, 25, username="private-slow-name")
    later = [audit_event(A.WEBAUTHN_FAILED, user=slow, facility=facility) for _ in range(5)]
    _backdate([*central, *later], hours=3)
    (warning,) = run_all_detections(facility)
    assert (warning.detail["kind"], warning.detail["count"], warning.detail["window_minutes"]) == (
        "mfa_failure_burst",
        30,
        1440,
    )
    assert (warning.user_id, warning.facility_id) == (slow.pk, facility.pk)


def test_a_central_alarm_before_the_demotion_is_not_repeated_by_the_facility(facility):
    account = User.objects.create_user(username="private-alarmed-name", role=User.Role.SUPER_ADMIN, facility=facility)
    for _ in range(10):
        audit_event(A.MFA_FAILED, user=account, facility=None)
    assert _warnings(run_system_detections()) == [("mfa_failure_burst", 10, account.pk, None)]
    User.objects.filter(pk=account.pk).update(role=User.Role.STAFF)
    audit_event(A.MFA_FAILED, user=account, facility=facility)

    assert run_all_detections(facility) == []
    assert run_system_detections() == []
    alarms = AuditLog.objects.filter(action=A.SECURITY_VIOLATION, user=account)
    assert list(alarms.values_list("facility_id", flat=True)) == [None]


def test_a_facility_counts_no_rows_of_another_facility(facility, second_facility):
    """Rows in another facility's chain and central rows of its accounts stay out."""
    account, _ = _demoted_account(facility, A.MFA_FAILED, 9)
    audit_event(A.MFA_FAILED, user=account, facility=second_facility)
    other, _ = _demoted_account(second_facility, A.MFA_FAILED, 10, username="private-other-name")

    assert run_all_detections(facility) == []
    assert _warnings(run_all_detections(second_facility)) == [("mfa_failure_burst", 10, other.pk, second_facility.pk)]
    assert run_system_detections() == []


def test_central_failures_of_a_demoted_account_without_facility_alarm_centrally(facility, second_facility):
    """No facility counts an account without one; its central rows stay with the system scan."""
    account, _ = _demoted_account(None, A.MFA_FAILED, 10)

    assert run_all_detections(facility) == []
    assert run_all_detections(second_facility) == []
    assert _warnings(run_system_detections()) == [("mfa_failure_burst", 10, account.pk, None)]
    assert run_system_detections() == []
