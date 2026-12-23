"""A signed-in session posts the login form for another account (Refs #3330).

The refusal of a locked account and of an archived facility leaves an entry in
the audit chain of the account it names, also when that account belongs to
another facility than the session. The session itself stays as it was.
"""

import ast
import re
import time
from pathlib import Path

import pytest
from django.contrib.auth import SESSION_KEY
from django.core.cache import cache
from django.db import DataError, ProgrammingError, connection
from django.test import RequestFactory

import core
from core.models import AuditLog, User
from core.models.mfa import EncryptedTOTPDevice
from core.services.audit import log_audit_event
from core.services.audit.chain import verify_chain
from core.services.security.login_lockout import LOCKOUT_THRESHOLD
from core.services.security.sudo_mode import SUDO_SESSION_KEY
from tests._audit_context import audit_insert_contexts
from tests.test_rls_functional import as_rls_role, rls_test_role  # noqa: F401

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.postgres]
A = AuditLog.Action
IP = "192.0.2.34"
PASSWORD = "Synthetic-Pass-3330!"
FORMS = {"application": "/login/", "administration": "/admin-mgmt/login/"}

forms = pytest.mark.parametrize("path", FORMS.values(), ids=FORMS)
reasons = pytest.mark.parametrize("reason", ["locked", "facility_inactive"])
sessions = pytest.mark.parametrize("session_role", [User.Role.STAFF, User.Role.SUPER_ADMIN], ids=["staff", "system"])


@pytest.fixture(autouse=True)
def _isolated_cache():
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def session_user(session_role, facility):
    """The account of the running session; the system account belongs to the facility too."""
    return User.objects.create_user(username="session-account", password=PASSWORD, role=session_role, facility=facility)


def _sign_in(client, user):
    """Sign in with a second factor and an open sudo window, so no step stands before the login form."""
    client.force_login(user)
    session = client.session
    if user.is_super_admin:
        EncryptedTOTPDevice.objects.create(user=user, name="synthetic", confirmed=True)
        session["mfa_verified"] = True
        session[SUDO_SESSION_KEY] = int(time.time()) + 600
    session.save()
    # The first request of a session stamps its deadline and sends the cookie again.
    client.get("/login/")


def _target(facility, reason, role=User.Role.FACILITY_ADMIN):
    """An account the login form refuses for ``reason`` although the password is right."""
    user = User.objects.create_user(
        username="target-account", password=PASSWORD, role=role, facility=facility, is_staff=True
    )
    if reason == "locked":
        for _ in range(LOCKOUT_THRESHOLD):
            AuditLog.objects.create(user=user, facility=user.audit_facility, action=A.LOGIN_FAILED, ip_address=IP)
    else:
        facility.is_active = False
        facility.save()
    return user


def _context(cursor):
    cursor.execute(
        "SELECT current_setting('app.current_facility_id', true), current_setting('app.is_super_admin', true)"
    )
    return cursor.fetchone()


def _context_of(user):
    return (str(user.facility_id or ""), "true" if user.is_super_admin else "")


def _post(client, path, user, password=PASSWORD):
    return client.post(path, {"username": user.username, "password": password}, REMOTE_ADDR=IP)


def _page(response):
    """The page without its CSRF tokens, which differ with every answer."""
    return re.sub(r'(?<=")[A-Za-z0-9]{64}(?=")', "", response.content.decode())


def _assert_refused_like_a_wrong_password(client, path, session_user, target, role_name, reason):
    session_key = client.session.session_key
    with as_rls_role(role_name, facility_id=""):
        wrong = _post(client, path, target, "wrong")
    known = list(AuditLog.objects.values_list("pk", flat=True))
    with as_rls_role(role_name, facility_id="") as cursor, audit_insert_contexts() as contexts:
        refused = _post(client, path, target)
        left = _context(cursor)

    assert refused.status_code == wrong.status_code == 200
    assert _page(refused) == _page(wrong)
    assert refused.headers.keys() == wrong.headers.keys()
    assert refused.cookies.keys() == wrong.cookies.keys()

    entry = AuditLog.objects.exclude(pk__in=known).get()
    assert entry.action == A.LOGIN_FAILED
    assert entry.detail["reason"] == reason
    # What the lock counts: the account, the source address and the action.
    assert (entry.user, entry.ip_address) == (target, IP)
    assert entry.facility == target.facility
    # Written with the rights of the target's facility only, also from a system account.
    assert contexts == [(str(target.facility_id or ""), "")]
    chain = verify_chain(target.facility)
    assert chain.ok, chain.breaks
    assert chain.rows_checked == AuditLog.objects.filter(facility=target.facility).count()

    # The session goes on in its own context, as the account it was.
    assert left == _context_of(session_user)
    assert client.session.session_key == session_key
    assert client.session[SESSION_KEY] == str(session_user.pk)
    assert refused.wsgi_request.user == session_user
    assert refused.wsgi_request.current_facility == session_user.facility


@forms
@reasons
@sessions
def test_a_refused_account_of_another_facility_is_answered_like_a_wrong_password(
    client,
    session_user,
    second_facility,
    rls_test_role,  # noqa: F811
    path,
    reason,
):
    target = _target(second_facility, reason)
    _sign_in(client, session_user)
    _assert_refused_like_a_wrong_password(client, path, session_user, target, rls_test_role, reason)


@pytest.mark.parametrize(
    ("path", "reason", "session_role"),
    [
        (FORMS["application"], "locked", User.Role.STAFF),
        (FORMS["application"], "facility_inactive", User.Role.STAFF),
        (FORMS["administration"], "locked", User.Role.STAFF),
        # An archived facility closes the administration to its staff, see the next test.
        (FORMS["application"], "locked", User.Role.SUPER_ADMIN),
        (FORMS["application"], "facility_inactive", User.Role.SUPER_ADMIN),
        (FORMS["administration"], "locked", User.Role.SUPER_ADMIN),
        (FORMS["administration"], "facility_inactive", User.Role.SUPER_ADMIN),
    ],
)
def test_a_refused_account_of_the_own_facility_is_answered_like_a_wrong_password(
    client,
    session_user,
    facility,
    rls_test_role,  # noqa: F811
    path,
    reason,
):
    target = _target(facility, reason)
    _sign_in(client, session_user)
    _assert_refused_like_a_wrong_password(client, path, session_user, target, rls_test_role, reason)


def test_an_archived_facility_keeps_its_session_away_from_the_login_of_the_administration(
    client,
    staff_user,
    facility,
    rls_test_role,  # noqa: F811
):
    """The middleware answers before the form is read, so there is no attempt to record."""
    target = _target(facility, "facility_inactive")
    client.force_login(staff_user)
    known = AuditLog.objects.count()
    with as_rls_role(rls_test_role, facility_id=""):
        response = _post(client, FORMS["administration"], target)
    assert response.status_code == 403
    assert response.headers["X-Facility-Archived"] == "1"
    assert AuditLog.objects.count() == known


@forms
@sessions
def test_a_locked_account_without_a_facility_is_recorded_in_the_system_chain(
    client,
    session_user,
    rls_test_role,  # noqa: F811
    path,
):
    """An administrator who lost the facility; a system account is never locked, see the next test."""
    target = _target(None, "locked")
    _sign_in(client, session_user)
    _assert_refused_like_a_wrong_password(client, path, session_user, target, rls_test_role, "locked")


@forms
@sessions
def test_a_system_account_past_the_threshold_signs_in_instead_of_the_session(
    client,
    session_user,
    rls_test_role,  # noqa: F811
    path,
):
    """No lock applies to a system account, so the right password is no refused login."""
    target = _target(None, "locked", role=User.Role.SUPER_ADMIN)
    _sign_in(client, session_user)
    known = list(AuditLog.objects.values_list("pk", flat=True))
    with as_rls_role(rls_test_role, facility_id="") as cursor:
        response = _post(client, path, target)
        left = _context(cursor)
    assert response.status_code == 302
    entry = AuditLog.objects.exclude(pk__in=known).get()
    assert (entry.action, entry.user, entry.facility) == (A.LOGIN, target, None)
    assert verify_chain(None).ok
    # The account signed in now is the one the context belongs to.
    assert client.session[SESSION_KEY] == str(target.pk)
    assert left == ("", "true")


def _fail_the_insert(execute, sql, params, many, context):
    if sql.startswith('INSERT INTO "core_auditlog"'):
        return execute("SELECT 1 / 0", None, False, context)
    return execute(sql, params, many, context)


@forms
@reasons
def test_a_failing_entry_leaves_the_session_in_its_own_context(
    client,
    staff_user,
    second_facility,
    rls_test_role,  # noqa: F811
    path,
    reason,
):
    target = _target(second_facility, reason)
    client.force_login(staff_user)
    with as_rls_role(rls_test_role, facility_id="") as cursor:
        with connection.execute_wrapper(_fail_the_insert), pytest.raises(DataError, match="division by zero"):
            _post(client, path, target)
        assert _context(cursor) == _context_of(staff_user)


@pytest.mark.parametrize("action", [A.EXPORT, A.LOGIN_FAILED])
def test_an_ordinary_entry_of_a_signed_in_request_cannot_go_to_another_facility(
    staff_user,
    second_facility_user,
    rls_test_role,  # noqa: F811
    action,
):
    """Row-level security stays the net for an entry that names the wrong facility."""
    request = RequestFactory().post("/", REMOTE_ADDR=IP)
    request.user = staff_user
    with as_rls_role(rls_test_role, facility_id=staff_user.facility_id) as cursor:
        with pytest.raises(ProgrammingError, match="row-level security policy"):
            log_audit_event(
                request, action, user=second_facility_user, facility=second_facility_user.facility, detail={}
            )
        assert _context(cursor) == _context_of(staff_user)
    assert not AuditLog.objects.filter(facility=second_facility_user.facility).exists()


def test_only_the_login_forms_mark_an_entry_as_a_refused_login():
    """Every other caller that did so would lose the net of the test above."""
    root = Path(core.__file__).parent
    marked = {}
    for file in sorted(root.rglob("*.py")):
        for node in ast.walk(ast.parse(file.read_text())):
            if isinstance(node, ast.Call) and any(keyword.arg == "refused_login" for keyword in node.keywords):
                name = str(file.relative_to(root))
                marked[name] = marked.get(name, 0) + 1
    assert marked == {"admin_site.py": 2, "views/auth.py": 2}
