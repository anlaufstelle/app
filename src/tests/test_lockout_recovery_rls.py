"""RLS-Guards fuer anonyme Lockout-Recovery-Pfade (Refs #2111)."""

import re
import threading
import time
from unittest import mock

import pytest
from django.contrib.auth.tokens import default_token_generator
from django.core.cache import cache
from django.core.signing import TimestampSigner
from django.db import DatabaseError, connection
from django.test import Client as DjangoTestClient
from django.urls import reverse
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

from core.models import AuditLog, EncryptedTOTPDevice, User
from core.services.security import (
    build_recovery_token,
    generate_backup_codes,
    invite_token_generator,
    lockout_recovery,
    remaining_backup_codes,
)
from core.services.security.lockout_recovery import consume_recovery_token, verify_recovery_token
from core.services.security.login_lockout import LOCKOUT_THRESHOLD, is_locked, unlock
from core.services.security.recovery_mail import unlock_mail_anchor
from core.signals.audit import _set_session_vars, on_user_login_failed
from tests._retention_race_helpers import park_until_the_other_session_waits, run_threads, session_thread
from tests.test_rls_functional import (  # noqa: F401
    as_rls_role,
    facility_a_with_data,
    rls_test_role,
)


def _user_with_anchor(facility, username):
    user = User.objects.create_user(
        username=username,
        role=User.Role.STAFF,
        facility=facility,
    )
    AuditLog.objects.create(
        user=user,
        facility=facility,
        action=AuditLog.Action.LOGIN_FAILED,
        detail={"username": user.username},
    )
    return user, build_recovery_token(user)


@pytest.mark.django_db(transaction=True)
@pytest.mark.postgres
class TestLockoutRecoveryUnderProdRole:
    """Anonyme Requests funktionieren unter NOSUPERUSER/NOBYPASSRLS."""

    def test_verify_reads_anchor_with_target_facility_guc(
        self,
        rls_test_role,  # noqa: F811
        facility_a_with_data,  # noqa: F811
    ):
        user, token = _user_with_anchor(facility_a_with_data, "rls-recovery-verify")

        with as_rls_role(rls_test_role, facility_id=""):
            verified = verify_recovery_token(token)

        assert verified == user

    def test_consume_writes_unlock_with_target_facility_guc(
        self,
        rls_test_role,  # noqa: F811
        facility_a_with_data,  # noqa: F811
    ):
        user, token = _user_with_anchor(facility_a_with_data, "rls-recovery-consume")

        with as_rls_role(rls_test_role, facility_id=""):
            consumed = consume_recovery_token(token, ip_address="203.0.113.221")

        assert consumed == user
        unlock = AuditLog.objects.get(user=user, action=AuditLog.Action.LOGIN_UNLOCK)
        assert unlock.facility_id == facility_a_with_data.pk
        assert unlock.ip_address == "203.0.113.221"

    def test_backup_code_view_writes_unlock_with_target_facility_guc(
        self,
        client,
        rls_test_role,  # noqa: F811
        facility_a_with_data,  # noqa: F811
    ):
        user, _token = _user_with_anchor(facility_a_with_data, "rls-recovery-backup")
        EncryptedTOTPDevice.objects.create(user=user, name="authenticator", confirmed=True)
        code = generate_backup_codes(user)[0]

        with as_rls_role(rls_test_role, facility_id=""):
            response = client.post(
                reverse("core:lockout_recovery_backup_code"),
                {"username": user.username, "backup_code": code},
                REMOTE_ADDR="203.0.113.222",
            )

        assert response.status_code == 302
        unlock = AuditLog.objects.get(user=user, action=AuditLog.Action.LOGIN_UNLOCK)
        assert unlock.facility_id == facility_a_with_data.pk
        assert unlock.ip_address == "203.0.113.222"

    def test_backup_code_of_a_system_account_stays_valid(
        self,
        client,
        super_admin_user,
        rls_test_role,  # noqa: F811
    ):
        EncryptedTOTPDevice.objects.create(user=super_admin_user, name="authenticator", confirmed=True)
        code = generate_backup_codes(super_admin_user)[0]
        before = AuditLog.objects.count()

        with as_rls_role(rls_test_role, facility_id=""):
            response = client.post(
                reverse("core:lockout_recovery_backup_code"),
                {"username": super_admin_user.username, "backup_code": code},
            )

        assert (response.status_code, response.url) == (302, "/login/?recovered=1")
        assert remaining_backup_codes(super_admin_user) == 10
        assert AuditLog.objects.count() == before


IP = "192.0.2.19"


def _request_link(client, mailoutbox, user, ip=IP):
    """Request an unlock mail through the view; the path of its link, or ``None`` without a mail."""
    sent = len(mailoutbox)
    response = client.post(reverse("core:lockout_recovery_request"), {"email": user.email}, REMOTE_ADDR=ip)
    assert response.status_code == 302
    mails = mailoutbox[sent:]
    if not mails:
        return None
    assert len(mails) == 1
    return re.search(r"/account/recovery/confirm/[^/\s]+/", mails[0].body).group()


def _token(path):
    return path.rstrip("/").rsplit("/", 1)[-1]


def _link_unlocks(user):
    return AuditLog.objects.filter(user=user, action=AuditLog.Action.LOGIN_UNLOCK, detail__trigger="recovery_token")


def _rls_context():
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT current_setting('app.current_facility_id', true), current_setting('app.is_super_admin', true)"
        )
        return cursor.fetchone()


@pytest.mark.django_db(transaction=True)
@pytest.mark.postgres
@pytest.mark.parametrize("assigned", [True, False], ids=["assigned", "unassigned"])
class TestUnlockLinkAfterDemotion:
    """A system account locked itself out and became a facility account (Refs #3316).

    Its failed logins stand in the system chain, with or without an assigned
    facility. The lockout counts them, so the mailed link has to find them
    under the row level security of the app role as well.
    """

    @pytest.fixture(autouse=True)
    def _isolated_cache(self):
        cache.clear()
        yield
        cache.clear()

    @pytest.fixture
    def system_account(self, staff_user, assigned):
        """``promote`` and ``demote`` the account; ``fail`` logs in with a wrong password as the app role."""
        user, facility = staff_user, staff_user.facility

        class Account:
            def promote(self):
                user.role = User.Role.SUPER_ADMIN
                user.facility = facility if assigned else None
                user.save()

            def demote(self):
                user.role = User.Role.STAFF
                user.facility = facility
                user.save()

            def fail(self, rf, times=LOCKOUT_THRESHOLD):
                request = rf.post("/login/", REMOTE_ADDR=IP)
                for _ in range(times):
                    on_user_login_failed(None, {"username": user.username}, request)

        user.email = "demoted@example.org"
        user.save()
        account = Account()
        account.user = user
        account.facility = facility
        return account

    @pytest.fixture
    def demoted(self, system_account, rf, rls_test_role):  # noqa: F811
        """Locked by failures in the system chain, then demoted; unlocked once before."""
        unlock(system_account.user, unlocked_by=None)
        system_account.promote()
        with as_rls_role(rls_test_role, facility_id=""):
            system_account.fail(rf)
        system_account.demote()
        failures = AuditLog.objects.filter(user=system_account.user, action=AuditLog.Action.LOGIN_FAILED)
        assert set(failures.values_list("facility_id", flat=True)) == {None}
        return system_account.user

    @pytest.mark.parametrize("prior_unlock", [True, False], ids=["earlier-unlock", "first-unlock"])
    def test_mailed_link_unlocks_once(
        self,
        client,
        rf,
        mailoutbox,
        system_account,
        rls_test_role,  # noqa: F811
        prior_unlock,
    ):
        user, facility = system_account.user, system_account.facility
        if prior_unlock:
            unlock(user, unlocked_by=None)
        system_account.promote()
        with as_rls_role(rls_test_role, facility_id=""):
            system_account.fail(rf)
        failures = AuditLog.objects.filter(user=user, facility=None, action=AuditLog.Action.LOGIN_FAILED)
        assert failures.count() == LOCKOUT_THRESHOLD
        system_account.demote()

        with as_rls_role(rls_test_role, facility_id=facility.pk) as cursor:
            assert not failures.exists()
            assert is_locked(user, IP)
            path = _request_link(client, mailoutbox, user)
            opened = client.get(path, REMOTE_ADDR=IP)
            assert is_locked(user, IP)
            confirmed = client.post(path, REMOTE_ADDR=IP)
            assert (opened.status_code, confirmed.status_code, is_locked(user, IP)) == (200, 302, False)
            cursor.execute("SELECT current_user, row_security_active('core_auditlog')")
            assert cursor.fetchone() == (rls_test_role, True)
            assert client.post(path, REMOTE_ADDR=IP).status_code == 400
            assert client.get(path, REMOTE_ADDR=IP).status_code == 400

        assert str(failures.latest("timestamp", "id").pk) in path
        entry = _link_unlocks(user).get()
        assert entry.facility == facility
        assert entry.ip_address == IP
        assert entry.detail == {"unlocked_by": None, "trigger": "recovery_token"}

    def test_another_unlock_after_the_mail_spends_the_link(
        self,
        client,
        mailoutbox,
        demoted,
        rls_test_role,  # noqa: F811
    ):
        with as_rls_role(rls_test_role, facility_id=""):
            path = _request_link(client, mailoutbox, demoted)
            assert client.get(path, REMOTE_ADDR=IP).status_code == 200
            _set_session_vars(demoted.facility)
            unlock(demoted, unlocked_by=None)
            assert client.get(path, REMOTE_ADDR=IP).status_code == 400
            assert client.post(path, REMOTE_ADDR=IP).status_code == 400

        assert not _link_unlocks(demoted).exists()

    def test_failed_logins_after_the_mail_leave_the_link_valid(
        self,
        client,
        rf,
        mailoutbox,
        demoted,
        system_account,
        rls_test_role,  # noqa: F811
    ):
        with as_rls_role(rls_test_role, facility_id=""):
            path = _request_link(client, mailoutbox, demoted)
            system_account.fail(rf, times=3)
            assert client.post(path, REMOTE_ADDR=IP).status_code == 302
            assert not is_locked(demoted)

        chains = AuditLog.objects.filter(user=demoted, action=AuditLog.Action.LOGIN_FAILED)
        assert chains.filter(facility=demoted.facility).count() == 3

    def test_two_concurrent_uses_unlock_once(
        self,
        client,
        mailoutbox,
        demoted,
        rls_test_role,  # noqa: F811
    ):
        """The second use passed the first check and waits for the account row the first one holds."""
        with as_rls_role(rls_test_role, facility_id=""):
            path = _request_link(client, mailoutbox, demoted)
        first_holds_the_account = threading.Event()
        second = {}
        real_unlock = lockout_recovery.unlock

        def unlock_once_the_other_waits(*args, **kwargs):
            park_until_the_other_session_waits(first_holds_the_account, second)
            return real_unlock(*args, **kwargs)

        def use(wait_for=None):
            assert wait_for is None or wait_for.wait(timeout=10)
            with as_rls_role(rls_test_role, facility_id=""):
                return DjangoTestClient().post(path, REMOTE_ADDR=IP).status_code

        results, errors = {}, {}
        with mock.patch.object(lockout_recovery, "unlock", unlock_once_the_other_waits):
            run_threads(
                [
                    session_thread("first", use, results, errors),
                    session_thread("second", lambda: use(first_holds_the_account), results, errors, second),
                ]
            )

        assert errors == {}
        assert results == {"first": 302, "second": 400}
        assert _link_unlocks(demoted).count() == 1

    def test_expired_altered_foreign_and_inactive_links_are_rejected(
        self,
        demoted,
        second_facility_user,
        rls_test_role,  # noqa: F811
    ):
        foreign = AuditLog.objects.create(
            user=second_facility_user, facility=None, action=AuditLog.Action.LOGIN_FAILED, ip_address=IP
        )

        def is_valid(token, seconds=0):
            now = time.time()
            with mock.patch("django.core.signing.time.time", return_value=now + seconds):
                return verify_recovery_token(token) == demoted

        with as_rls_role(rls_test_role, facility_id=""):
            _set_session_vars(demoted.facility)
            token = build_recovery_token(demoted)
            assert is_valid(token)
            assert is_valid(token, seconds=30 * 60 - 5)
            assert not is_valid(token, seconds=30 * 60 + 5)

            altered = token[:-1] + ("A" if token[-1] != "A" else "B")
            assert not is_valid(altered)

            foreign_anchor = TimestampSigner(salt=lockout_recovery._SALT).sign(f"{demoted.pk}:{foreign.pk}")
            assert not is_valid(foreign_anchor)

            demoted.is_active = False
            demoted.save()
            assert not is_valid(token)
            assert consume_recovery_token(token, ip_address=None) is None

        assert not _link_unlocks(demoted).exists()

    def test_reads_leave_the_facility_context_narrow(
        self,
        demoted,
        second_facility,
        rls_test_role,  # noqa: F811
    ):
        rows = AuditLog.objects.filter(user=demoted)
        previous = rows.get(action=AuditLog.Action.LOGIN_UNLOCK)
        own = (str(demoted.facility_id), "")
        with as_rls_role(rls_test_role, facility_id=""):
            _set_session_vars(second_facility)
            assert unlock_mail_anchor(demoted) == str(previous.pk)
            assert _rls_context() == (str(second_facility.pk), "")
            token = build_recovery_token(demoted)
            assert _rls_context() == (str(second_facility.pk), "")
            assert not rows.exists()

            assert verify_recovery_token(token) == demoted
            assert _rls_context() == own
            assert not rows.filter(facility=None).exists()

            assert consume_recovery_token(token, ip_address=None) == demoted
            assert _rls_context() == own
            assert not rows.filter(facility=None).exists()

            _set_session_vars(second_facility)
            assert not rows.exists()

            _set_session_vars(None, is_super_admin=True)
            build_recovery_token(demoted)
            assert _rls_context() == ("", "true")
            _set_session_vars(None)

    @pytest.mark.parametrize("call", ["build", "verify", "consume", "mail"])
    def test_failing_read_leaves_the_facility_context_narrow(
        self,
        demoted,
        rls_test_role,  # noqa: F811
        call,
    ):
        own = (str(demoted.facility_id), "")
        failed = []

        def fail_audit_reads(execute, sql, params, many, context):
            if 'FROM "core_auditlog"' in sql:
                failed.append(_rls_context())
                return execute("SELECT 1 / 0", None, False, context)
            return execute(sql, params, many, context)

        with as_rls_role(rls_test_role, facility_id=""):
            _set_session_vars(demoted.facility)
            token = build_recovery_token(demoted)
            steps = {
                "build": lambda: build_recovery_token(demoted),
                "verify": lambda: verify_recovery_token(token),
                "consume": lambda: consume_recovery_token(token, ip_address=None),
                "mail": lambda: unlock_mail_anchor(demoted),
            }
            with connection.execute_wrapper(fail_audit_reads), pytest.raises(DatabaseError):
                steps[call]()
            assert failed == [(own[0], "true")]
            assert _rls_context() == own
            assert not AuditLog.objects.filter(facility=None).exists()

    def test_link_never_unlocks_a_current_system_account(
        self,
        client,
        rf,
        mailoutbox,
        system_account,
        rls_test_role,  # noqa: F811
    ):
        system_account.promote()
        with as_rls_role(rls_test_role, facility_id=""):
            system_account.fail(rf)
            path = _request_link(client, mailoutbox, system_account.user)
            client.post(path, REMOTE_ADDR=IP)

        unlocks = AuditLog.objects.filter(user=system_account.user, action=AuditLog.Action.LOGIN_UNLOCK)
        assert not unlocks.exists()

    def test_spent_link_does_not_hold_back_a_working_one(
        self,
        client,
        rf,
        mailoutbox,
        system_account,
        rls_test_role,  # noqa: F811
    ):
        """A link mailed before the failed logins is spent; the one after them goes out at once."""
        user = system_account.user
        unlock(user, unlocked_by=None)
        system_account.promote()
        with as_rls_role(rls_test_role, facility_id=""):
            spent = _request_link(client, mailoutbox, user, ip="192.0.2.1")
            assert verify_recovery_token(_token(spent)) is None
            system_account.fail(rf)
        system_account.demote()

        with as_rls_role(rls_test_role, facility_id=""):
            working = _request_link(client, mailoutbox, user, ip="192.0.2.2")
            assert working is not None
            assert _request_link(client, mailoutbox, user, ip="192.0.2.3") is None
            assert client.post(working, REMOTE_ADDR=IP).status_code == 302
            assert not is_locked(user)

            system_account.fail(rf)
            assert is_locked(user)
            next_link = _request_link(client, mailoutbox, user, ip="192.0.2.4")
            assert next_link not in (None, working)
            assert client.post(next_link, REMOTE_ADDR=IP).status_code == 302
            assert not is_locked(user)


@pytest.mark.django_db(transaction=True)
@pytest.mark.postgres
def test_link_mailed_before_a_move_unlocks_once_in_the_new_facility(
    client,
    rf,
    mailoutbox,
    staff_user,
    second_facility,
    rls_test_role,  # noqa: F811
):
    """The failed logins and the mail belong to the former facility (Refs #3316)."""
    cache.clear()
    user, former = staff_user, staff_user.facility
    user.email = "moved@example.org"
    user.save()
    request = rf.post("/login/", REMOTE_ADDR=IP)
    with as_rls_role(rls_test_role, facility_id=""):
        for _ in range(LOCKOUT_THRESHOLD):
            on_user_login_failed(None, {"username": user.username}, request)
        path = _request_link(client, mailoutbox, user)
    failures = AuditLog.objects.filter(user=user, action=AuditLog.Action.LOGIN_FAILED)
    assert list(failures.values_list("facility", flat=True)) == [former.pk] * LOCKOUT_THRESHOLD
    assert str(failures.latest("timestamp", "id").pk) in path
    user.facility = second_facility
    user.save()

    with as_rls_role(rls_test_role, facility_id=second_facility.pk):
        assert not failures.exists()
        assert is_locked(user, IP)
        assert client.post(path, REMOTE_ADDR=IP).status_code == 302
        assert not is_locked(user, IP)
        assert client.post(path, REMOTE_ADDR=IP).status_code == 400
        assert client.get(path, REMOTE_ADDR=IP).status_code == 400

    assert _link_unlocks(user).get().facility == second_facility
    cache.clear()


@pytest.mark.django_db(transaction=True)
@pytest.mark.postgres
@pytest.mark.parametrize(
    ("start", "at_unlock", "at_failures", "end", "by_admin"),
    [
        pytest.param("B", "A", "B", "B", False, id="return-to-B-link"),
        pytest.param("B", "A", "B", "B", True, id="return-to-B-admin"),
        pytest.param("B", "B", "A", "A", False, id="B-to-A"),
        pytest.param("A", "A", "B", "B", False, id="A-to-B"),
        pytest.param("A", "A", "system", "B", False, id="A-via-system-to-B"),
        pytest.param("A", "A", "system", "A", False, id="A-via-system-to-A"),
    ],
)
def test_a_new_lock_after_a_move_gets_a_fresh_single_use_link(
    client,
    rf,
    mailoutbox,
    staff_user,
    admin_user,
    second_facility,
    rls_test_role,  # noqa: F811
    start,
    at_unlock,
    at_failures,
    end,
    by_admin,
):
    """An unlock in another chain spends the first link and ends its cooldown (Refs #3316)."""
    cache.clear()
    user = staff_user
    user.email = "moved@example.org"
    facilities = {"A": user.facility, "B": second_facility, "system": user.facility}

    def move(destination):
        user.facility = facilities[destination]
        user.role = User.Role.SUPER_ADMIN if destination == "system" else User.Role.STAFF
        user.save()

    def fail_logins():
        request = rf.post("/login/", REMOTE_ADDR=IP)
        with as_rls_role(rls_test_role, facility_id=""):
            for _ in range(LOCKOUT_THRESHOLD):
                on_user_login_failed(None, {"username": user.username}, request)

    move(start)
    fail_logins()
    with as_rls_role(rls_test_role, facility_id=""):
        assert is_locked(user, IP)
        first = _request_link(client, mailoutbox, user)
        assert first is not None

    move(at_unlock)
    with as_rls_role(rls_test_role, facility_id=user.facility_id if by_admin else ""):
        if by_admin:
            unlock(user, unlocked_by=admin_user)
        else:
            assert client.post(first, REMOTE_ADDR=IP).status_code == 302
        assert not is_locked(user, IP)

    move(at_failures)
    fail_logins()
    move(end)
    with as_rls_role(rls_test_role, facility_id="") as cursor:
        assert is_locked(user, IP)
        second = _request_link(client, mailoutbox, user)
        assert second not in (None, first)
        assert _request_link(client, mailoutbox, user) is None
        assert client.post(first, REMOTE_ADDR=IP).status_code == 400
        assert is_locked(user, IP)
        assert client.post(second, REMOTE_ADDR=IP).status_code == 302
        assert not is_locked(user, IP)
        assert client.post(second, REMOTE_ADDR=IP).status_code == 400
        assert client.post(first, REMOTE_ADDR=IP).status_code == 400
        cursor.execute("SELECT current_user, row_security_active('core_auditlog')")
        assert cursor.fetchone() == (rls_test_role, True)

    unlocks = AuditLog.objects.filter(user=user, action=AuditLog.Action.LOGIN_UNLOCK).order_by("timestamp")
    assert list(unlocks.values_list("facility_id", "detail__trigger")) == [
        (facilities[at_unlock].pk, "admin" if by_admin else "recovery_token"),
        (facilities[end].pk, "recovery_token"),
    ]
    cache.clear()


@pytest.mark.django_db(transaction=True)
@pytest.mark.postgres
class TestPasswordSetupUnlockUnderProdRole:
    """Reset-Confirm und Invite-Setup (anonym) heben den Lockout unter NOSUPERUSER/NOBYPASSRLS auf.

    Beide Wege laufen ueber ``revoke_credentials`` (Refs #1965): ``lift_lockout``
    schreibt LOGIN_UNLOCK ueber den request-losen Helper ``audit_event``, waehrend
    die Session-GUCs fuer den anonymen Request noch auf ``''`` stehen
    (FacilityScopeMiddleware). Ohne Sync auf den Ziel-Kontext verletzt der
    INSERT die WITH-CHECK-Policy (Migration 0085) — NACHDEM das Passwort
    bereits gespeichert ist: 500er statt Weiterleitung, keine Unlock- und
    keine CREDENTIALS_REVOKED-Zeile (Refs #2391).
    """

    @pytest.mark.parametrize(
        ("route", "token_generator", "trigger", "usable_password"),
        [
            ("/invite/{uid}/{token}/", invite_token_generator, "invite_setup", False),
            ("/password-reset/{uid}/{token}/", default_token_generator, "password_reset", True),
        ],
        ids=["invite", "password_reset"],
    )
    def test_set_password_writes_unlock_and_revoked_with_target_facility_guc(
        self,
        client,
        rls_test_role,  # noqa: F811
        facility_a_with_data,  # noqa: F811
        route,
        token_generator,
        trigger,
        usable_password,
    ):
        user = User.objects.create_user(
            username=f"rls-setup-{trigger}",
            email=f"{trigger}@example.org",
            role=User.Role.STAFF,
            facility=facility_a_with_data,
        )
        if usable_password:
            user.set_password("Altes!Passw0rd")
        else:
            user.set_unusable_password()
        user.save(update_fields=["password"])
        url = route.format(uid=urlsafe_base64_encode(force_bytes(user.pk)), token=token_generator.make_token(user))
        new_password = "SetupChos3n!Pwd"

        with as_rls_role(rls_test_role, facility_id=""):
            response = client.get(url, follow=True)
            assert response.status_code == 200
            response = client.post(
                response.redirect_chain[-1][0],
                {"new_password1": new_password, "new_password2": new_password},
                REMOTE_ADDR="203.0.113.230",
            )

        assert response.status_code == 302
        unlock = AuditLog.objects.get(user=user, action=AuditLog.Action.LOGIN_UNLOCK)
        assert unlock.facility_id == facility_a_with_data.pk
        assert unlock.detail["trigger"] == trigger
        assert unlock.ip_address == "203.0.113.230"
        revoked = AuditLog.objects.get(user=user, action=AuditLog.Action.CREDENTIALS_REVOKED)
        assert revoked.facility_id == facility_a_with_data.pk
        assert revoked.detail["reason"] == trigger
