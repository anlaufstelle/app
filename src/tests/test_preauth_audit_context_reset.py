"""An anonymous request gives the database context of an account back (Refs #3330).

The recovery pages write audit entries for an account nobody is signed in to.
They take over its facility and, for a system account, the system flag. After
the entry is written, the rest of the request has to run without either.
"""

import re

import pytest
from django.contrib.auth.models import AnonymousUser
from django.contrib.auth.tokens import default_token_generator
from django.core.cache import cache
from django.db import DataError, OperationalError, connection, transaction
from django.http import HttpResponse
from django.test import RequestFactory
from django.urls import reverse
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode
from django_ratelimit.exceptions import Ratelimited

from core.models import AuditLog, EncryptedTOTPDevice, User
from core.services.audit import log_audit_event
from core.services.security import build_recovery_token, generate_backup_codes, invite_token_generator
from core.services.security.login_lockout import LOCKOUT_THRESHOLD
from core.signals.audit import _set_session_vars, on_user_login_failed, restored_session_vars
from core.views.errors import permission_denied
from core.views.mixins import anonymous_session_required
from tests._audit_context import audit_insert_contexts
from tests.test_rls_functional import as_rls_role, rls_test_role  # noqa: F401

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.postgres]
A = AuditLog.Action
IP = "192.0.2.33"
EMAIL = "recovery@example.org"
NEW_PASSWORD = "Synthetic-New-Pass-3330!"


def _context(cursor):
    cursor.execute(
        "SELECT current_setting('app.current_facility_id', true), current_setting('app.is_super_admin', true)"
    )
    return cursor.fetchone()


@pytest.fixture(autouse=True)
def _isolated_cache():
    cache.clear()
    yield
    cache.clear()


@pytest.fixture(params=[User.Role.SUPER_ADMIN, User.Role.STAFF], ids=["system-account", "facility-account"])
def account(request, facility):
    user = User.objects.create_user(
        username="recovery-account",
        email=EMAIL,
        password="Synthetic-Old-Pass-3330!",
        role=request.param,
        facility=facility,
    )
    for _ in range(LOCKOUT_THRESHOLD):
        AuditLog.objects.create(user=user, facility=user.audit_facility, action=A.LOGIN_FAILED, ip_address=IP)
    return user


def _set_password(client, user, url_name, generator):
    uid = urlsafe_base64_encode(force_bytes(user.pk))
    opened = client.get(reverse(url_name, kwargs={"uidb64": uid, "token": generator.make_token(user)}))
    return client.post(opened.url, {"new_password1": NEW_PASSWORD, "new_password2": NEW_PASSWORD}, REMOTE_ADDR=IP)


def _reset_request(client, user):
    return client.post(reverse("password_reset"), {"email": EMAIL}, REMOTE_ADDR=IP)


def _reset_confirm(client, user):
    return _set_password(client, user, "password_reset_confirm", default_token_generator)


def _invite_confirm(client, user):
    return _set_password(client, user, "invite_confirm", invite_token_generator)


def _unlock_request(client, user):
    return client.post(reverse("core:lockout_recovery_request"), {"email": EMAIL}, REMOTE_ADDR=IP)


def _unlock_open(client, user):
    path = reverse("core:lockout_recovery_confirm", kwargs={"token": build_recovery_token(user)})
    return client.get(path, REMOTE_ADDR=IP)


def _unlock_confirm(client, user):
    path = reverse("core:lockout_recovery_confirm", kwargs={"token": build_recovery_token(user)})
    return client.post(path, REMOTE_ADDR=IP)


def _backup_code(client, user):
    data = {"username": user.username, "backup_code": user.unused_code}
    return client.post(reverse("core:lockout_recovery_backup_code"), data, REMOTE_ADDR=IP)


def _login(client, user):
    data = {"username": user.username, "password": "wrong"}
    return client.post("/login/", data, REMOTE_ADDR=IP)


PATHS = {
    "reset-request": (_reset_request, A.PASSWORD_RESET_REQUESTED),
    "reset-confirm": (_reset_confirm, A.CREDENTIALS_REVOKED),
    "invite-confirm": (_invite_confirm, A.CREDENTIALS_REVOKED),
    "unlock-request": (_unlock_request, A.PASSWORD_RESET_REQUESTED),
    "unlock-open": (_unlock_open, None),
    "unlock-confirm": (_unlock_confirm, None),
    "backup-code": (_backup_code, A.BACKUP_CODES_USED),
    "failed-login": (_login, A.LOGIN_FAILED),
}


@pytest.mark.parametrize("path", PATHS)
def test_an_anonymous_request_ends_without_the_context_of_the_account(
    client,
    account,
    rls_test_role,  # noqa: F811
    path,
):
    call, action = PATHS[path]
    # A backup code unlocks only next to a confirmed second factor (Refs #3365).
    EncryptedTOTPDevice.objects.create(user=account, name="app", confirmed=True)
    account.unused_code = generate_backup_codes(account)[0]
    with as_rls_role(rls_test_role, facility_id="") as cursor:
        response = call(client, account)
        left = _context(cursor)
    assert response.status_code < 500
    if path == "backup-code" and account.is_super_admin:
        # A system account is never locked: its code stays valid and nothing is recorded (Refs #3365).
        assert response.url == "/login/?recovered=1"
        assert not AuditLog.objects.filter(action=action, user=account).exists()
    elif action is not None:
        # The entry itself is still written in the chain of the account.
        entry = AuditLog.objects.filter(action=action, user=account).latest("timestamp")
        assert entry.facility == account.audit_facility
    assert left == ("", "")


@pytest.mark.parametrize("account", [User.Role.STAFF], ids=["facility-account"], indirect=True)
def test_the_locked_sign_in_ends_without_the_context_of_the_account(
    client,
    account,
    rls_test_role,  # noqa: F811
):
    """Correct password during the lock; a system account is never locked."""
    with as_rls_role(rls_test_role, facility_id="") as cursor:
        response = client.post(
            "/login/", {"username": account.username, "password": "Synthetic-Old-Pass-3330!"}, REMOTE_ADDR=IP
        )
        left = _context(cursor)
    assert response.status_code == 200
    assert AuditLog.objects.filter(user=account, action=A.LOGIN_FAILED, detail__reason="locked").count() == 1
    assert left == ("", "")


def test_an_archived_facility_ends_the_sign_in_without_its_context(
    client,
    facility,
    rls_test_role,  # noqa: F811
):
    password = "Synthetic-Pass-3330!"
    User.objects.create_user(username="archived-account", password=password, role=User.Role.STAFF, facility=facility)
    facility.is_active = False
    facility.save()
    with as_rls_role(rls_test_role, facility_id="") as cursor:
        response = client.post("/login/", {"username": "archived-account", "password": password}, REMOTE_ADDR=IP)
        left = _context(cursor)
    assert response.status_code == 200
    assert AuditLog.objects.get(detail__reason="facility_inactive").facility == facility
    assert left == ("", "")


@pytest.mark.parametrize("reason", ["locked", "facility_inactive"])
def test_the_login_of_the_administration_ends_without_the_context_of_the_account(
    client,
    facility,
    rls_test_role,  # noqa: F811
    reason,
):
    """Both refusals with a correct password; the administration has a login form of its own."""
    password = "Synthetic-Pass-3330!"
    user = User.objects.create_user(
        username="admin-account",
        password=password,
        role=User.Role.FACILITY_ADMIN,
        facility=facility,
        is_staff=True,
    )
    if reason == "locked":
        for _ in range(LOCKOUT_THRESHOLD):
            AuditLog.objects.create(user=user, facility=facility, action=A.LOGIN_FAILED, ip_address=IP)
    else:
        facility.is_active = False
        facility.save()
    with as_rls_role(rls_test_role, facility_id="") as cursor:
        response = client.post("/admin-mgmt/login/", {"username": user.username, "password": password}, REMOTE_ADDR=IP)
        left = _context(cursor)
    assert response.status_code == 200
    assert AuditLog.objects.filter(user=user, detail__reason=reason).count() == 1
    assert left == ("", "")


@pytest.mark.parametrize("call", [_reset_request, _unlock_request])
def test_a_mail_held_back_ends_without_the_context_of_the_account(
    client,
    account,
    mailoutbox,
    rls_test_role,  # noqa: F811
    call,
):
    """The repeated request writes an entry of its own instead of sending a second mail."""
    with as_rls_role(rls_test_role, facility_id="") as cursor:
        call(client, account)
        call(client, account)
        left = _context(cursor)
    assert len(mailoutbox) == 1
    assert AuditLog.objects.filter(user=account, detail__reason="mail_cooldown").count() == 1
    assert left == ("", "")


def _preauth_request():
    request = RequestFactory().post("/", REMOTE_ADDR=IP)
    request.user = AnonymousUser()
    return request


def _log(account):
    return log_audit_event(
        _preauth_request(), A.PASSWORD_RESET_REQUESTED, user=account, facility=account.audit_facility, detail={}
    )


FOUND = {"empty": False, "facility": False, "system": True}


@pytest.fixture(params=FOUND)
def found_context(request, second_facility, rls_test_role):  # noqa: F811
    """A context the caller works in: none, another facility, or a system account."""
    with as_rls_role(rls_test_role, facility_id="") as cursor:
        _set_session_vars(second_facility if request.param != "empty" else None, is_super_admin=FOUND[request.param])
        yield cursor, _context(cursor)
        _set_session_vars(None)


def test_the_audit_helper_restores_the_context_it_found(account, found_context):
    """The caller may have set a context of its own; the helper puts that one back."""
    cursor, before = found_context
    entry = _log(account)
    assert _context(cursor) == before
    assert entry.facility == account.audit_facility


def test_a_failed_login_restores_the_context_it_found(account, found_context):
    """A signed-in session can post the login form too and keeps its own context."""
    cursor, before = found_context
    on_user_login_failed(None, {"username": account.username}, _preauth_request())
    assert _context(cursor) == before


def test_a_rejected_request_rate_restores_the_context_it_found(facility, found_context):
    """The entry about the rejection names nobody and belongs to the system chain."""
    cursor, before = found_context
    with audit_insert_contexts() as contexts:
        assert permission_denied(_preauth_request(), Ratelimited()).status_code == 429
    assert contexts == [("", "")]
    assert _context(cursor) == before


@pytest.mark.parametrize(
    "session_role", [None, User.Role.STAFF, User.Role.SUPER_ADMIN], ids=["none", "staff", "system"]
)
def test_a_rejected_login_rate_ends_with_the_context_of_the_session(
    client,
    account,
    second_facility,
    ratelimit_enabled,
    rls_test_role,  # noqa: F811
    session_role,
):
    """Too many attempts on an account of another facility; the entry names the session, not that account."""
    user = None
    if session_role is not None:
        user = User.objects.create_user(username="session-account", role=session_role, facility=second_facility)
        client.force_login(user)
    with as_rls_role(rls_test_role, facility_id="") as cursor:
        assert [_login(client, account).status_code for _ in range(6)] == [200] * 5 + [429]
        left = _context(cursor)
    entry = AuditLog.objects.get(action=A.RATE_LIMITED)
    assert (entry.user, entry.facility) == (user, user.audit_facility if user else None)
    expected = {None: ("", ""), User.Role.STAFF: (str(second_facility.pk), "")}
    assert left == expected.get(session_role, (str(second_facility.pk), "true"))


def test_nested_calls_each_restore_the_context_they_found(account, facility, second_facility, found_context):
    cursor, outer = found_context
    with restored_session_vars():
        _set_session_vars(second_facility, is_super_admin=True)
        with restored_session_vars():
            _set_session_vars(facility)
            _log(account)
            assert _context(cursor) == (str(facility.pk), "")
        assert _context(cursor) == (str(second_facility.pk), "true")
    assert _context(cursor) == outer


def _fail_the_insert(execute, sql, params, many, context):
    if sql.startswith('INSERT INTO "core_auditlog"'):
        return execute("SELECT 1 / 0", None, False, context)
    return execute(sql, params, many, context)


def _fail_the_first_read(execute, sql, params, many, context):
    """Fails before the entry opens its savepoint, so the caller's transaction is the one that breaks."""
    if 'FROM "core_auditlog"' in sql:
        return execute("SELECT 1 / 0", None, False, context)
    return execute(sql, params, many, context)


@pytest.mark.parametrize("fail", [_fail_the_insert, _fail_the_first_read])
@pytest.mark.parametrize("write", ["helper", "failed-login"])
def test_a_failing_entry_shows_its_own_error_and_restores_the_context(account, found_context, fail, write):
    cursor, before = found_context
    call = {
        "helper": lambda: _log(account),
        "failed-login": lambda: on_user_login_failed(None, {"username": account.username}, _preauth_request()),
    }[write]
    with connection.execute_wrapper(fail), pytest.raises(DataError, match="division by zero"):
        call()
    assert _context(cursor) == before


@pytest.mark.parametrize("fail", [_fail_the_insert, _fail_the_first_read])
def test_a_failing_entry_in_a_transaction_shows_its_own_error_and_restores_the_context(account, found_context, fail):
    """The aborted transaction accepts no statement; its rollback takes the context back."""
    cursor, before = found_context
    with pytest.raises(DataError, match="division by zero"), transaction.atomic():
        with connection.execute_wrapper(fail):
            _log(account)
    assert _context(cursor) == before


def test_a_transaction_marked_for_rollback_shows_the_error_that_marked_it(account, facility, found_context):
    """Django refuses statements in such a transaction although the database would take them."""
    cursor, before = found_context
    with pytest.raises(ValueError, match="synthetic"), transaction.atomic(), restored_session_vars():
        _set_session_vars(facility)
        with transaction.atomic(savepoint=False):
            raise ValueError("synthetic")
    assert _context(cursor) == before


def test_a_lost_connection_shows_its_own_error_and_leaves_no_context(facility):
    """The next statement of the request gets a new connection, which starts without a context."""
    try:
        with pytest.raises(OperationalError, match="terminating connection"), restored_session_vars():
            _set_session_vars(facility, is_super_admin=True)
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_terminate_backend(pg_backend_pid())")
        with connection.cursor() as cursor:
            assert [value or "" for value in _context(cursor)] == ["", ""]
    finally:
        connection.close()


@pytest.mark.parametrize("ending", ["answer", "error"])
def test_a_link_view_ends_with_the_context_it_found(account, found_context, ending):
    cursor, before = found_context

    @anonymous_session_required
    def view(request):
        _set_session_vars(account.facility, is_super_admin=account.is_super_admin)
        if ending == "error":
            raise ValueError("synthetic")
        return HttpResponse("ok")

    if ending == "error":
        with pytest.raises(ValueError, match="synthetic"):
            view(_preauth_request())
    else:
        assert view(_preauth_request()).status_code == 200
    assert _context(cursor) == before


@pytest.mark.parametrize("path", ["reset-request", "unlock-request", "unlock-open", "backup-code"])
def test_a_signed_in_session_keeps_its_context_on_the_link_pages(
    client,
    account,
    second_facility_user,
    rls_test_role,  # noqa: F811
    path,
):
    """The page refuses the request; the session goes on in its own facility."""
    call, _action = PATHS[path]
    account.unused_code = "unused"
    client.force_login(second_facility_user)
    with as_rls_role(rls_test_role, facility_id="") as cursor:
        response = call(client, account)
        left = _context(cursor)
    assert response.status_code == 403
    assert left == (str(second_facility_user.facility_id), "")


def test_a_signed_in_session_keeps_its_context_after_a_failed_login(
    client,
    account,
    second_facility_user,
    rls_test_role,  # noqa: F811
):
    client.force_login(second_facility_user)
    with as_rls_role(rls_test_role, facility_id="") as cursor:
        assert _login(client, account).status_code == 200
        left = _context(cursor)
    assert left == (str(second_facility_user.facility_id), "")


def test_an_entry_of_a_signed_in_request_leaves_the_context_alone(
    second_facility_user,
    rls_test_role,  # noqa: F811
):
    request = _preauth_request()
    request.user = second_facility_user
    facility = second_facility_user.facility
    with as_rls_role(rls_test_role, facility_id=facility.pk) as cursor:
        log_audit_event(request, A.EXPORT, user=second_facility_user, facility=facility, detail={})
        assert _context(cursor) == (str(facility.pk), "")


def test_the_unlock_mail_still_leads_to_a_link(
    client,
    account,
    mailoutbox,
    rls_test_role,  # noqa: F811
):
    """Resetting the context must not break the steps that follow in the same request."""
    with as_rls_role(rls_test_role, facility_id=""):
        assert _unlock_request(client, account).status_code == 302
    assert re.search(r"/account/recovery/confirm/[^/\s]+/", mailoutbox[-1].body)
