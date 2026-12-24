"""The right password of an account without access to the administration (Refs #3330).

Django refuses an account without the staff flag at ``/admin-mgmt/login/``. The
refusal leaves one entry in the audit chain of the account and looks like a wrong
password. It is no failed attempt: whoever takes the wrong login page must not
lock the account, raise an alarm or lose an unlock link.
"""

import re
import time
from unittest.mock import patch

import pytest
from django.contrib.auth import SESSION_KEY
from django.core.cache import cache
from django.urls import reverse

from core.models import AuditLog, Facility, User
from core.models.mfa import EncryptedTOTPDevice
from core.services.audit.chain import verify_chain
from core.services.compliance import breach_detection
from core.services.compliance.breach_detection import (
    detect_anonymous_login_bursts,
    detect_distributed_login_attack,
    detect_failed_login_burst,
    detect_super_admin_login_bursts,
    run_all_detections,
    run_system_detections,
)
from core.services.security.lockout_recovery import (
    build_recovery_token,
    consume_recovery_token,
    verify_recovery_token,
)
from core.services.security.login_lockout import LOCKOUT_THRESHOLD, is_locked, locked_user_ids, unlock
from core.services.security.sudo_mode import SUDO_SESSION_KEY
from tests._audit_context import audit_insert_contexts
from tests.test_rls_functional import as_rls_role, rls_test_role  # noqa: F401

A = AuditLog.Action
IP = "192.0.2.41"
PASSWORD = "Synthetic-Pass-3330!"
ADMIN_LOGIN = "/admin-mgmt/login/"
REASON = "no_admin_access"
ALARM_THRESHOLD = 20


@pytest.fixture(autouse=True)
def _isolated_cache():
    cache.clear()
    yield
    cache.clear()


def _account(facility, role=User.Role.STAFF, **fields):
    return User.objects.create_user(
        username="target-account", password=PASSWORD, role=role, facility=facility, is_staff=False, **fields
    )


def _entries(user, count, *, reason=None, ip=IP):
    detail = {"username": user.username} | ({"reason": reason} if reason else {})
    for number in range(count):
        AuditLog.objects.create(
            user=user,
            facility=user.audit_facility,
            action=A.LOGIN_FAILED,
            ip_address=ip.format(number + 1),
            detail=detail,
        )


def _post(client, user, password=PASSWORD, path=ADMIN_LOGIN):
    return client.post(path, {"username": user.username, "password": password}, REMOTE_ADDR=IP)


def _page(response):
    """The page without its CSRF tokens, which differ with every answer."""
    return re.sub(r'(?<=")[A-Za-z0-9]{64}(?=")', "", response.content.decode())


def _context(cursor):
    cursor.execute(
        "SELECT current_setting('app.current_facility_id', true), current_setting('app.is_super_admin', true)"
    )
    return cursor.fetchone()


def _start_session(client, facility, role):
    """A running session of another account; returns the database context it works in."""
    if role is None:
        return None, ("", "")
    user = User.objects.create_user(username="session-account", password=PASSWORD, role=role, facility=facility)
    client.force_login(user)
    session = client.session
    if user.is_super_admin:
        EncryptedTOTPDevice.objects.create(user=user, name="synthetic", confirmed=True)
        session["mfa_verified"] = True
        session[SUDO_SESSION_KEY] = int(time.time()) + 600
    session.save()
    # The first request of a session stamps its deadline and sends the cookie again.
    client.get("/login/")
    return user, (str(facility.pk), "true" if user.is_super_admin else "")


@pytest.mark.django_db(transaction=True)
@pytest.mark.postgres
@pytest.mark.parametrize(
    "session_role", [None, User.Role.STAFF, User.Role.SUPER_ADMIN], ids=["signed-out", "staff", "system"]
)
@pytest.mark.parametrize("state", ["ordinary", "locked", "archived", "without-facility", "system-account"])
def test_the_refusal_is_recorded_once_and_answered_like_a_wrong_password(
    client,
    facility,
    second_facility,
    rls_test_role,  # noqa: F811
    state,
    session_role,
):
    role = User.Role.SUPER_ADMIN if state == "system-account" else User.Role.STAFF
    target = _account(None if state == "without-facility" else second_facility, role)
    if state == "locked":
        _entries(target, LOCKOUT_THRESHOLD)
    elif state == "archived":
        second_facility.is_active = False
        second_facility.save()
    session_user, session_context = _start_session(client, facility, session_role)

    with as_rls_role(rls_test_role, facility_id=""):
        wrong = _post(client, target, "wrong")
    known = list(AuditLog.objects.values_list("pk", flat=True))
    with as_rls_role(rls_test_role, facility_id="") as cursor, audit_insert_contexts() as contexts:
        refused = _post(client, target)
        left = _context(cursor)

    assert refused.status_code == wrong.status_code == 200
    assert _page(refused) == _page(wrong)
    assert refused.headers.keys() == wrong.headers.keys()
    assert refused.cookies.keys() == wrong.cookies.keys()

    entry = AuditLog.objects.exclude(pk__in=known).get()
    assert (entry.action, entry.user, entry.ip_address) == (A.LOGIN_FAILED, target, IP)
    assert entry.facility == target.audit_facility
    assert entry.detail["reason"] == REASON
    assert entry.detail["username"] == target.username
    assert PASSWORD not in str(entry.detail)
    own = target.audit_facility
    assert contexts == [(str(own.pk) if own else "", "true" if target.is_super_admin else "")]
    chain = verify_chain(own)
    assert chain.ok, chain.breaks

    assert left == session_context
    assert client.session.get(SESSION_KEY) == (str(session_user.pk) if session_user else None)


@pytest.mark.django_db
def test_an_inactive_account_is_recorded_like_a_wrong_password(client, facility):
    target = _account(facility, is_active=False)
    _post(client, target)
    entry = AuditLog.objects.get(user=target)
    assert entry.action == A.LOGIN_FAILED
    assert "reason" not in entry.detail


@pytest.mark.django_db
def test_an_account_with_access_leaves_no_refusal(client, admin_user):
    assert _post(client, admin_user, "testpass123").status_code == 302
    assert not AuditLog.objects.filter(action=A.LOGIN_FAILED).exists()


@pytest.mark.django_db
def test_the_wrong_login_page_does_not_lock_the_account(client, facility):
    target = _account(facility)
    for _ in range(LOCKOUT_THRESHOLD):
        assert _post(client, target).status_code == 200
    assert AuditLog.objects.filter(user=target, detail__reason=REASON).count() == LOCKOUT_THRESHOLD
    assert not is_locked(target, ip_address=IP)
    assert not is_locked(target)
    assert locked_user_ids([target], User.objects.all()) == set()
    assert _post(client, target, path="/login/").status_code == 302


@pytest.mark.django_db
def test_wrong_passwords_at_the_administration_still_lock_the_account(client, facility):
    target = _account(facility)
    for _ in range(LOCKOUT_THRESHOLD - 1):
        _post(client, target, "wrong")
    _post(client, target)
    assert not is_locked(target, ip_address=IP)
    _post(client, target, "wrong")
    assert is_locked(target, ip_address=IP)
    assert _post(client, target, path="/login/").status_code == 200


@pytest.mark.django_db
@pytest.mark.parametrize("reason", [None, "locked", "facility_inactive"])
def test_every_other_failed_login_still_counts_for_the_lock(facility, reason):
    target = _account(facility)
    _entries(target, LOCKOUT_THRESHOLD - 1, reason=reason)
    _entries(target, 1, reason=REASON)
    assert not is_locked(target, ip_address=IP)
    _entries(target, 1, reason=reason)
    assert is_locked(target, ip_address=IP)
    assert is_locked(target)
    assert locked_user_ids([target], User.objects.all()) == {target.pk}


@pytest.mark.django_db
@pytest.mark.parametrize("reason", [None, "locked", "facility_inactive"])
@pytest.mark.parametrize("candidates", [False, True])
def test_the_breach_check_counts_failed_attempts_only(facility, reason, candidates):
    target = _account(facility)
    _entries(target, ALARM_THRESHOLD, reason=REASON, ip="198.51.100.{}")
    _entries(target, ALARM_THRESHOLD - 1, reason=reason)
    assert detect_failed_login_burst(facility, candidates=candidates) == []
    assert detect_distributed_login_attack(facility, candidates=candidates) == []
    _entries(target, 1, reason=reason)
    assert [found["count"] for found in detect_failed_login_burst(facility, candidates=candidates)] == [ALARM_THRESHOLD]
    # Ten sources of failed attempts, among them the one used so far.
    _entries(target, 9, reason=reason, ip="203.0.113.{}")
    assert [found["count"] for found in detect_distributed_login_attack(facility, candidates=candidates)] == [10]


@pytest.mark.django_db
def test_no_scan_raises_an_alarm_for_the_wrong_login_page(facility):
    _entries(_account(facility), 60, reason=REASON, ip="198.51.100.{}")
    assert run_all_detections(facility) == []
    assert run_system_detections() == []


def _in_chain(facility, user, count, reason=None):
    """Entries the account left in the chain of *facility* before it moved away."""
    detail = {"reason": reason} if reason else {}
    for _ in range(count):
        AuditLog.objects.create(user=user, facility=facility, action=A.LOGIN_FAILED, ip_address=IP, detail=detail)


@pytest.fixture
def counted_scopes():
    """The facilities whose rows the decision under the account lock counts, in order."""
    original, scopes = breach_detection._sign_in_burst, []

    def count(kind, scope, account, now=None):
        scopes.append((kind, scope))
        return original(kind, scope, account, now)

    with patch.object(breach_detection, "_sign_in_burst", count):
        yield scopes


@pytest.mark.django_db
@pytest.mark.parametrize("failed_there", [0, 1], ids=["refusals only", "with a failed attempt"])
def test_only_a_failed_attempt_makes_a_former_facility_count(
    facility, second_facility, organization, counted_scopes, failed_there
):
    """The entries of the wrong login page alone start no count that cannot find anything."""
    other = Facility.objects.create(organization=organization, name="Dritte Stelle")
    target = _account(second_facility)
    _in_chain(second_facility, target, ALARM_THRESHOLD - 1)
    _in_chain(other, target, 1)
    _in_chain(facility, target, ALARM_THRESHOLD, REASON)
    _in_chain(facility, target, failed_there)

    # All chains together name the account, no single one reaches the threshold.
    assert run_system_detections(collected={}) == []

    former = [other, facility] if failed_there else [other]
    assert counted_scopes == [
        ("failed_login_burst", second_facility),
        *(("failed_login_burst", scope) for scope in sorted(former, key=lambda scope: scope.pk)),
    ]


@pytest.mark.django_db
@pytest.mark.parametrize("reason", [None, "locked", "facility_inactive"])
@pytest.mark.parametrize("refusals", [0, 5])
def test_failed_attempts_in_a_former_facility_still_warn_there(facility, second_facility, reason, refusals):
    target = _account(second_facility)
    _in_chain(facility, target, refusals, REASON)
    _in_chain(facility, target, ALARM_THRESHOLD - 1, reason)
    assert run_system_detections(collected={}) == []

    _in_chain(facility, target, 1, reason)
    (alarm,) = run_system_detections(collected={})
    assert (alarm.facility, alarm.user) == (facility, target)
    assert (alarm.detail["kind"], alarm.detail["count"]) == ("failed_login_burst", ALARM_THRESHOLD)
    assert alarm.detail["threshold"] == ALARM_THRESHOLD


@pytest.mark.django_db
@pytest.mark.parametrize("action", [A.MFA_FAILED, A.WEBAUTHN_FAILED])
def test_a_failed_second_factor_in_a_former_facility_still_warns_there(facility, second_facility, action):
    target = _account(second_facility)
    _in_chain(facility, target, 5, REASON)
    for _ in range(10):
        AuditLog.objects.create(user=target, facility=facility, action=action, ip_address=IP)
    (alarm,) = run_system_detections(collected={})
    assert (alarm.facility, alarm.detail["kind"], alarm.detail["count"]) == (facility, "mfa_failure_burst", 10)


@pytest.mark.django_db
@pytest.mark.parametrize("candidates", [False, True])
def test_the_alarm_for_system_accounts_counts_failed_attempts_only(facility, candidates):
    target = _account(facility, User.Role.SUPER_ADMIN)
    _entries(target, LOCKOUT_THRESHOLD, reason=REASON)
    _entries(target, LOCKOUT_THRESHOLD - 1)
    assert detect_super_admin_login_bursts(candidates=candidates) == []
    _entries(target, 1)
    findings = detect_super_admin_login_bursts(candidates=candidates)
    assert [found["count"] for found in findings] == [LOCKOUT_THRESHOLD]


@pytest.mark.django_db
def test_entries_of_a_deleted_account_are_no_attempts_on_unknown_names():
    """Without account and facility an entry looks like one for an unknown name."""

    def entries(count, detail):
        for _ in range(count):
            AuditLog.objects.create(action=A.LOGIN_FAILED, ip_address=IP, detail=detail)

    entries(ALARM_THRESHOLD, {"reason": REASON})
    entries(ALARM_THRESHOLD - 1, {})
    assert detect_anonymous_login_bursts() == []
    entries(1, {})
    assert [found["count"] for found in detect_anonymous_login_bursts()] == [ALARM_THRESHOLD]


@pytest.mark.django_db
def test_an_unlock_link_survives_the_wrong_login_page(client, facility):
    target = _account(facility)
    _entries(target, LOCKOUT_THRESHOLD)
    token = build_recovery_token(target)
    _post(client, target)
    assert verify_recovery_token(token) == target
    # A link requested afterwards is bound to the same failed attempt.
    later = build_recovery_token(target)
    assert consume_recovery_token(token, ip_address=IP) == target
    assert not is_locked(target, ip_address=IP)
    assert verify_recovery_token(token) is None
    assert verify_recovery_token(later) is None


@pytest.mark.django_db
def test_the_wrong_login_page_after_an_unlock_gives_a_link_nothing_to_unlock(client, facility):
    target = _account(facility)
    _entries(target, LOCKOUT_THRESHOLD)
    unlock(target, unlocked_by=None, trigger="cli")
    _post(client, target)
    assert verify_recovery_token(build_recovery_token(target)) is None
    _entries(target, 1)
    assert verify_recovery_token(build_recovery_token(target)) == target


def _lockout_list(client, super_admin_user):
    """The accounts ``/system/lockouts/`` shows: name -> (failed attempts, last address)."""
    client.force_login(super_admin_user)
    response = client.get(reverse("core:system_lockout_list"))
    assert response.status_code == 200
    return {row["user"].username: (row["fail_count"], row["last_ip"]) for row in response.context["locked_rows"]}


@pytest.mark.django_db
def test_the_lockout_list_leaves_out_the_wrong_login_page(client, facility, super_admin_user):
    target = _account(facility)
    for _ in range(LOCKOUT_THRESHOLD):
        assert _post(client, target).status_code == 200
    assert _lockout_list(client, super_admin_user) == {}

    client.logout()
    for _ in range(LOCKOUT_THRESHOLD):
        _post(client, target, "wrong")
    assert _lockout_list(client, super_admin_user) == {target.username: (LOCKOUT_THRESHOLD, IP)}


@pytest.mark.django_db
@pytest.mark.parametrize("reason", [None, "locked", "facility_inactive"])
def test_the_lockout_list_counts_every_other_failed_login(client, facility, super_admin_user, reason):
    target = _account(facility)
    _entries(target, LOCKOUT_THRESHOLD - 1, reason=reason)
    _entries(target, 3, reason=REASON, ip="198.51.100.{}")
    assert _lockout_list(client, super_admin_user) == {}

    _entries(target, 1, reason=reason)
    # Later refusals at the wrong login page change neither the count nor the last address.
    _entries(target, 3, reason=REASON, ip="198.51.100.{}")
    assert _lockout_list(client, super_admin_user) == {target.username: (LOCKOUT_THRESHOLD, IP)}
