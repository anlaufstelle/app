"""A locked account gets the answer of a wrong password (Refs #3232).

Before, a correct password against a locked account produced its own lockout
message on both login surfaces, so a caller learned that the password was
right. Now locked, unknown and wrongly typed accounts get one answer; every
failed attempt carries the same fixed hint on the lock and the ways out. A
correct password during the lock no longer revokes offline key and sessions,
while the failed-login trail and the alarms keep counting the attempt.
"""

import re
from datetime import timedelta

import pytest
from django.contrib.auth.hashers import make_password
from django.contrib.auth.tokens import default_token_generator
from django.contrib.sessions.models import Session
from django.test import Client

from core.models import AuditLog, User
from core.services.compliance.breach_detection import detect_failed_login_burst
from core.services.security import LOCKOUT_THRESHOLD
from core.services.security.login_lockout import lockout_hint

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _without_ratelimit(settings):
    settings.RATELIMIT_ENABLE = False


APP_LOGIN_URL = "/login/"
ADMIN_LOGIN_URL = "/admin-mgmt/login/"
IP = "192.0.2.77"
PASSWORD = "testpass123"
# The full hint, written out independently of the production helper, so a
# hint that loses its unlock paths fails here.
EXPECTED_HINT = (
    "Nach mehreren Fehlversuchen kann ein Konto vorübergehend gesperrt sein. Dann wird auch das richtige "
    "Passwort abgelehnt. Die Sperre endet nach 15 Minuten ohne weiteren Versuch. Sofort entsperren lässt sie "
    "sich auf der Anmeldeseite der Anwendung per E-Mail-Link, Backup-Code oder „Passwort vergessen?“ oder "
    "durch die Administration. Ist Ihre Einrichtung archiviert, wenden Sie sich an die Systemverwaltung."
)
# Headers whose value must not depend on the account either.
COMPARED_HEADER_VALUES = (
    "Content-Type",
    "Cache-Control",
    "Vary",
    "X-Frame-Options",
    "X-Content-Type-Options",
    "Referrer-Policy",
    "Cross-Origin-Opener-Policy",
)


def _seed_failures(user, count=LOCKOUT_THRESHOLD, ip=IP):
    for _ in range(count):
        AuditLog.objects.create(
            facility=user.facility,
            user=user,
            action=AuditLog.Action.LOGIN_FAILED,
            ip_address=ip,
            detail={"username": user.username},
        )


def _post(client, url, username, password):
    return client.post(url, {"username": username, "password": password}, REMOTE_ADDR=IP)


def _error_box(response):
    """The rendered error block of the app login page, without the form token."""
    match = re.search(r'<div id="login-errors".*?</div>', response.content.decode(), re.S)
    assert match, response.content.decode()[:2000]
    return match.group(0)


def _header_shape(response):
    return (
        tuple(sorted(response.headers)),
        tuple(response.headers.get(name) for name in COMPARED_HEADER_VALUES),
        # Token values and absolute expiration timestamps vary per request.
        # Compare all attributes including Max-Age and whether Expires is set.
        tuple(
            (name, tuple(sorted((key, bool(value) if key == "expires" else value) for key, value in cookie.items())))
            for name, cookie in sorted(response.cookies.items())
        ),
    )


def _answers(client, url, staff_user, other_user):
    """Locked (right and wrong password), unlocked wrong password, unknown name."""
    _seed_failures(staff_user)
    return {
        "locked, correct password": _post(client, url, staff_user.username, PASSWORD),
        "locked, wrong password": _post(client, url, staff_user.username, "wrong-password"),
        "unlocked, wrong password": _post(client, url, other_user.username, "wrong-password"),
        "unknown name": _post(client, url, "nobody-with-this-name", "wrong-password"),
    }


class TestAppLoginSameAnswer:
    def test_locked_unknown_and_wrong_password_get_one_answer(self, client, staff_user, lead_user):
        answers = _answers(client, APP_LOGIN_URL, staff_user, lead_user)

        for case, response in answers.items():
            assert response.status_code == 200, case
            assert response.wsgi_request.user.is_anonymous, case
            assert response.templates[0].name == "auth/login.html", case
        shapes = {case: _header_shape(response) for case, response in answers.items()}
        assert len(set(shapes.values())) == 1, shapes
        boxes = {case: _error_box(response) for case, response in answers.items()}
        assert len(set(boxes.values())) == 1, boxes
        errors = {case: tuple(response.context["form"].non_field_errors()) for case, response in answers.items()}
        assert len(set(errors.values())) == 1, errors

    def test_every_failed_attempt_shows_the_fixed_lockout_hint(self, client, staff_user, lead_user):
        answers = _answers(client, APP_LOGIN_URL, staff_user, lead_user)

        for case, response in answers.items():
            assert EXPECTED_HINT in response.content.decode(), case
        # The hint belongs to the error block, not to the plain login page.
        assert EXPECTED_HINT not in client.get(APP_LOGIN_URL).content.decode()

    def test_lock_starts_exactly_at_the_threshold(self, client, staff_user):
        _seed_failures(staff_user, LOCKOUT_THRESHOLD - 1)
        assert _post(client, APP_LOGIN_URL, staff_user.username, PASSWORD).status_code == 302

        client.logout()
        _seed_failures(staff_user, 1)
        response = _post(client, APP_LOGIN_URL, staff_user.username, PASSWORD)
        assert response.status_code == 200
        assert response.wsgi_request.user.is_anonymous

    def test_correct_password_during_the_lock_keeps_offline_key_and_sessions(self, client, staff_user):
        other_browser = client.__class__()
        other_browser.force_login(staff_user)
        session_key = other_browser.session.session_key
        salt = staff_user.ensure_offline_key_salt()
        _seed_failures(staff_user)

        response = _post(client, APP_LOGIN_URL, staff_user.username, PASSWORD)

        assert response.status_code == 200
        staff_user.refresh_from_db()
        assert staff_user.offline_key_salt == salt
        assert Session.objects.filter(session_key=session_key).exists()
        assert not AuditLog.objects.filter(user=staff_user, action=AuditLog.Action.CREDENTIALS_REVOKED).exists()

    def test_attempt_during_the_lock_keeps_audit_trail_and_alarm(self, client, staff_user, lead_user):
        # One row below the alarm threshold; the blocked attempt is the row that
        # reaches it. A second account of the facility stays out of the finding.
        alarm_threshold = 20
        _seed_failures(staff_user, alarm_threshold - 1)
        _seed_failures(lead_user, alarm_threshold - 1, ip="198.51.100.3")
        assert detect_failed_login_burst(staff_user.facility) == []
        before = AuditLog.objects.filter(user=staff_user, action=AuditLog.Action.LOGIN_FAILED).count()

        _post(client, APP_LOGIN_URL, staff_user.username, PASSWORD)

        rows = AuditLog.objects.filter(user=staff_user, action=AuditLog.Action.LOGIN_FAILED)
        assert rows.count() == before + 1
        blocked = rows.get(detail__reason="locked")
        assert blocked.ip_address == IP
        assert blocked.facility_id == staff_user.facility_id
        findings = detect_failed_login_burst(staff_user.facility)
        assert [(f["kind"], f["user_id"], f["count"]) for f in findings] == [
            ("failed_login_burst", staff_user.pk, alarm_threshold)
        ]


class TestAdminLoginSameAnswer:
    def test_locked_unknown_wrong_password_and_non_staff_get_one_answer(self, client, admin_user, staff_user):
        non_staff = User.objects.create_user(
            username="no-admin-access",
            password=PASSWORD,
            role=User.Role.ASSISTANT,
            facility=staff_user.facility,
            is_staff=False,
        )
        answers = _answers(client, ADMIN_LOGIN_URL, admin_user, staff_user)
        answers["non-staff, correct password"] = _post(client, ADMIN_LOGIN_URL, non_staff.username, PASSWORD)

        for case, response in answers.items():
            assert response.status_code == 200, case
            assert response.wsgi_request.user.is_anonymous, case
            assert EXPECTED_HINT in response.content.decode(), case
        shapes = {case: _header_shape(response) for case, response in answers.items()}
        assert len(set(shapes.values())) == 1, shapes
        errors = {case: tuple(response.context["form"].non_field_errors()) for case, response in answers.items()}
        assert len(set(errors.values())) == 1, errors
        assert EXPECTED_HINT in next(iter(errors.values()))

    def test_field_errors_alone_also_carry_the_hint(self, client):
        response = _post(client, ADMIN_LOGIN_URL, "   ", "some-password")

        assert response.status_code == 200
        assert response.context["form"].errors.get("username"), response.context["form"].errors
        assert EXPECTED_HINT in response.context["form"].non_field_errors()
        assert EXPECTED_HINT in response.content.decode()

    def test_correct_password_during_the_lock_keeps_offline_key_and_logs_the_attempt(self, client, admin_user):
        salt = admin_user.ensure_offline_key_salt()
        _seed_failures(admin_user)

        _post(client, ADMIN_LOGIN_URL, admin_user.username, PASSWORD)

        admin_user.refresh_from_db()
        assert admin_user.offline_key_salt == salt
        blocked = AuditLog.objects.get(user=admin_user, action=AuditLog.Action.LOGIN_FAILED, detail__reason="locked")
        assert blocked.ip_address == IP


class TestLockoutHint:
    def test_hint_names_the_lockout_window(self, monkeypatch):
        from core.services.security import login_lockout

        assert str(lockout_hint()) == EXPECTED_HINT
        monkeypatch.setattr(login_lockout, "LOCKOUT_WINDOW", timedelta(minutes=16))
        assert "16" in str(lockout_hint())
        assert "15" not in str(lockout_hint())


def _with_outdated_hash(user):
    """Store a valid hash from a hasher that is no longer the preferred one."""
    user.password = make_password(PASSWORD, hasher="pbkdf2_sha256")
    user.save(update_fields=["password"])
    return user.password


@pytest.mark.parametrize("url", [APP_LOGIN_URL, ADMIN_LOGIN_URL])
class TestRejectedLoginHasNoSideEffects:
    """A refused login must not upgrade the password hash (Refs #3232).

    The upgrade changes the stored hash, which ends every session and every
    reset link of the account; a refused login would then reveal the correct
    password and disturb the account holder.
    """

    def test_locked_correct_password_keeps_hash_sessions_and_reset_links(self, client, admin_user, url):
        old_hash = _with_outdated_hash(admin_user)
        other_browser = Client()
        other_browser.force_login(admin_user)
        token = default_token_generator.make_token(admin_user)
        _seed_failures(admin_user)

        response = _post(client, url, admin_user.username, PASSWORD)

        assert response.wsgi_request.user.is_anonymous
        admin_user.refresh_from_db()
        assert admin_user.password == old_hash
        assert other_browser.get("/").wsgi_request.user.is_authenticated
        assert default_token_generator.check_token(admin_user, token)

    def test_archived_facility_correct_password_keeps_hash(self, client, admin_user, url):
        old_hash = _with_outdated_hash(admin_user)
        salt = admin_user.ensure_offline_key_salt()
        other_browser = Client()
        other_browser.force_login(admin_user)
        existing = Session.objects.get(session_key=other_browser.session.session_key)
        admin_user.facility.is_active = False
        admin_user.facility.save(update_fields=["is_active"])

        response = _post(client, url, admin_user.username, PASSWORD)

        assert response.wsgi_request.user.is_anonymous
        admin_user.refresh_from_db()
        assert admin_user.password == old_hash
        assert admin_user.offline_key_salt == salt
        assert Session.objects.get(pk=existing.pk).session_data == existing.session_data

    def test_allowed_login_still_upgrades_the_hash(self, client, admin_user, url):
        old_hash = _with_outdated_hash(admin_user)

        response = _post(client, url, admin_user.username, PASSWORD)

        assert response.status_code == 302
        admin_user.refresh_from_db()
        assert admin_user.password != old_hash
        assert admin_user.check_password(PASSWORD, rehash=False)


NEW_PASSWORD = "an-entirely-new-passphrase-42"


def _reset_during_the_lock_check(monkeypatch, url, user):
    """Change the password once, after the password check and before the login."""

    def reset_then_unlocked(*args, **kwargs):
        if not getattr(reset_then_unlocked, "done", False):
            reset_then_unlocked.done = True
            User.objects.filter(pk=user.pk).update(password=make_password(NEW_PASSWORD))
        return False

    target = "core.views.auth.is_locked" if url == APP_LOGIN_URL else "core.services.security.is_locked"
    monkeypatch.setattr(target, reset_then_unlocked)


def _comparable(url, response):
    shape = (_header_shape(response), tuple(response.context["form"].non_field_errors()))
    return shape + ((_error_box(response),) if url == APP_LOGIN_URL else ())


@pytest.mark.parametrize("url", [APP_LOGIN_URL, ADMIN_LOGIN_URL])
def test_archived_facility_gets_the_same_answer_as_a_wrong_password(admin_user, url):
    """The public answer stays the same while the audit records the actual reason."""
    username = admin_user.username
    wrong = _post(Client(), url, username, "wrong-password")
    admin_user.facility.is_active = False
    admin_user.facility.save(update_fields=["is_active"])
    archived = _post(Client(), url, username, PASSWORD)
    archived_wrong = _post(Client(), url, username, "wrong-password")

    assert _comparable(url, archived) == _comparable(url, wrong)
    assert _comparable(url, archived_wrong) == _comparable(url, wrong)
    for response in (wrong, archived, archived_wrong):
        assert response.status_code == 200
        assert response.wsgi_request.user.is_anonymous
        assert "_auth_user_id" not in response.wsgi_request.session
        assert EXPECTED_HINT in response.content.decode()
        assert "Ihre Einrichtung ist archiviert." not in response.content.decode()
    failures = AuditLog.objects.filter(user=admin_user, action=AuditLog.Action.LOGIN_FAILED)
    blocked = failures.get(detail__reason="facility_inactive")
    assert blocked.facility_id == admin_user.facility_id
    assert blocked.ip_address == IP


@pytest.mark.parametrize("url", [APP_LOGIN_URL, ADMIN_LOGIN_URL])
class TestFinalPasswordCheck:
    """The held-back hash upgrade decides the login (Refs #3232).

    A password changed between the form check and the login must refuse the
    login with the answer of a wrong password; otherwise the session would
    bind to the new hash and survive the reset.
    """

    def test_password_changed_before_the_login_refuses_like_a_wrong_password(
        self, client, admin_user, staff_user, monkeypatch, url
    ):
        _with_outdated_hash(admin_user)
        wrong = _post(Client(), url, staff_user.username, "wrong-password")
        _reset_during_the_lock_check(monkeypatch, url, admin_user)
        failed_before = AuditLog.objects.filter(user=admin_user, action=AuditLog.Action.LOGIN_FAILED).count()

        response = _post(client, url, admin_user.username, PASSWORD)

        assert response.status_code == 200
        assert response.wsgi_request.user.is_anonymous
        assert client.get("/").wsgi_request.user.is_anonymous
        assert _comparable(url, response) == _comparable(url, wrong)
        assert EXPECTED_HINT in response.content.decode()
        failed = AuditLog.objects.filter(user=admin_user, action=AuditLog.Action.LOGIN_FAILED)
        assert failed.count() == failed_before + 1
        admin_user.refresh_from_db()
        assert admin_user.check_password(NEW_PASSWORD, rehash=False)

    def test_refused_login_keeps_no_password_on_the_user(self, client, admin_user, url):
        _with_outdated_hash(admin_user)
        _seed_failures(admin_user)

        response = _post(client, url, admin_user.username, PASSWORD)

        checked_user = response.context["form"].user_cache
        assert checked_user is not None
        assert PASSWORD not in repr(vars(checked_user))


@pytest.mark.parametrize("url", [APP_LOGIN_URL, ADMIN_LOGIN_URL])
@pytest.mark.parametrize("outdated, expected", [(False, (1, 0)), (True, (1, 1))], ids=["current", "outdated"])
def test_successful_login_checks_the_password_once(client, admin_user, monkeypatch, url, outdated, expected):
    """One verification per login, plus one new hash only when an upgrade is due."""
    from django.contrib.auth import hashers

    if outdated:
        _with_outdated_hash(admin_user)
    calls = {"verify": 0, "make": 0}
    verify, make = hashers.verify_password, hashers.make_password

    def counting_verify(*args, **kwargs):
        calls["verify"] += 1
        return verify(*args, **kwargs)

    def counting_make(*args, **kwargs):
        calls["make"] += 1
        return make(*args, **kwargs)

    monkeypatch.setattr(hashers, "verify_password", counting_verify)
    monkeypatch.setattr(hashers, "make_password", counting_make)

    response = _post(client, url, admin_user.username, PASSWORD)

    assert response.status_code == 302
    assert (calls["verify"], calls["make"]) == expected
