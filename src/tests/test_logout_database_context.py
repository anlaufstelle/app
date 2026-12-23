"""A sign-out ends the database context of the account too (Refs #3330).

The entry about the sign-out is written in the context of the account. What
follows in the same request belongs to nobody who is signed in.
"""

import time

import pytest
from django.contrib.auth import SESSION_KEY
from django.db import DataError, connection
from django.utils import timezone

from core.middleware.session_idle import ABSOLUTE_DEADLINE_KEY, SessionIdleRefreshMiddleware
from core.models import AuditLog, User
from core.models.mfa import EncryptedTOTPDevice
from core.services.audit.chain import verify_chain
from core.services.security.sudo_mode import SUDO_SESSION_KEY
from core.signals.audit import _set_session_vars
from tests._audit_context import audit_insert_contexts
from tests.test_rls_functional import as_rls_role, rls_test_role  # noqa: F401

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.postgres]
LOGOUT = AuditLog.Action.LOGOUT
ACCOUNTS = {
    "staff": (User.Role.STAFF, True),
    "administrator": (User.Role.FACILITY_ADMIN, True),
    "system-assigned": (User.Role.SUPER_ADMIN, True),
    "system": (User.Role.SUPER_ADMIN, False),
}
APPLICATION, ADMINISTRATION = "/logout/", "/admin-mgmt/logout/"
# Staff has no access to the administration, so not to its sign-out either.
sign_outs = pytest.mark.parametrize(
    ("account", "path"),
    [(name, APPLICATION) for name in ACCOUNTS] + [(name, ADMINISTRATION) for name in ACCOUNTS if name != "staff"],
    indirect=["account"],
)


@pytest.fixture(params=ACCOUNTS)
def account(request, facility):
    role, assigned = ACCOUNTS[request.param]
    return User.objects.create_user(
        username="leaving-account", role=role, facility=facility if assigned else None, is_staff=True
    )


def _sign_in(client, user, **values):
    """Sign in with a second factor and an open sudo window, as the administration asks for."""
    EncryptedTOTPDevice.objects.create(user=user, name="synthetic", confirmed=True)
    client.force_login(user)
    session = client.session
    session.update({"mfa_verified": True, SUDO_SESSION_KEY: int(time.time()) + 600, **values})
    session.save()


def _context(cursor):
    cursor.execute(
        "SELECT current_setting('app.current_facility_id', true), current_setting('app.is_super_admin', true)"
    )
    return cursor.fetchone()


def _assert_recorded(account, contexts):
    """One entry in the chain of the account, written with the rights of its facility only."""
    assert AuditLog.objects.get(action=LOGOUT, user=account).facility == account.audit_facility
    assert contexts == [(str(account.audit_facility.pk) if account.audit_facility else "", "")]
    assert verify_chain(account.audit_facility).ok


@sign_outs
def test_a_sign_out_leaves_no_context(
    client,
    account,
    rls_test_role,  # noqa: F811
    path,
):
    _sign_in(client, account)
    with as_rls_role(rls_test_role, facility_id="") as cursor, audit_insert_contexts() as contexts:
        response = client.post(path)
        left = _context(cursor)
    assert (response.status_code, response.url) == (302, "/login/")
    assert SESSION_KEY not in client.session
    _assert_recorded(account, contexts)
    assert left == ("", "")


@sign_outs
def test_the_page_after_a_sign_out_needs_no_context(
    client,
    account,
    settings_obj,
    rls_test_role,  # noqa: F811
    path,
):
    """A form that names the page itself as its target gets a page instead of a redirect."""
    _sign_in(client, account)
    with as_rls_role(rls_test_role, facility_id="") as cursor:
        response = client.post(path, {"next": path})
        left = _context(cursor)
    assert response.status_code == 200
    assert response.templates[0].name == "registration/logged_out.html"
    # The template context still reads this setting of the facility; the page does not show it.
    assert b"offline-key-max-age" not in response.content
    assert left == ("", "")


@pytest.mark.parametrize("found", ["empty", "other-facility", "system"])
def test_an_expired_session_goes_on_without_a_context(
    rf,
    account,
    second_facility,
    rls_test_role,  # noqa: F811
    client,
    found,
):
    """The session ends before the middleware that sets the context, on a connection used before."""
    _sign_in(client, account, **{ABSOLUTE_DEADLINE_KEY: timezone.now().timestamp() - 1})
    request = rf.get("/login/")
    request.session, request.user = client.session, account
    reached = []
    with as_rls_role(rls_test_role, facility_id="") as cursor, audit_insert_contexts() as contexts:
        _set_session_vars(second_facility if found == "other-facility" else None, is_super_admin=found == "system")
        SessionIdleRefreshMiddleware(lambda passed: reached.append((passed.user, _context(cursor))))(request)
    [(user, context)] = reached
    assert user.is_anonymous
    assert context == ("", "")
    _assert_recorded(account, contexts)


@pytest.mark.parametrize(("path", "status"), [("/login/", 200), ("/clients/", 302)])
def test_the_page_of_an_expired_session_is_served_without_a_context(
    client,
    account,
    rls_test_role,  # noqa: F811
    path,
    status,
):
    _sign_in(client, account, **{ABSOLUTE_DEADLINE_KEY: timezone.now().timestamp() - 1})
    with as_rls_role(rls_test_role, facility_id="") as cursor, audit_insert_contexts() as contexts:
        response = client.get(path)
        left = _context(cursor)
    assert response.status_code == status
    _assert_recorded(account, contexts)
    assert left == ("", "")


def _fail_the_insert(execute, sql, params, many, context):
    if sql.startswith('INSERT INTO "core_auditlog"'):
        return execute("SELECT 1 / 0", None, False, context)
    return execute(sql, params, many, context)


def test_a_failing_entry_shows_its_own_error_and_keeps_the_account_signed_in(
    client,
    account,
    rls_test_role,  # noqa: F811
):
    """Without the entry there is no sign-out, so the context still has its account."""
    _sign_in(client, account)
    with as_rls_role(rls_test_role, facility_id="") as cursor:
        with connection.execute_wrapper(_fail_the_insert), pytest.raises(DataError, match="division by zero"):
            client.post("/logout/")
        left = _context(cursor)
    assert client.session[SESSION_KEY] == str(account.pk)
    assert left == (str(account.audit_facility.pk) if account.audit_facility else "", "")
