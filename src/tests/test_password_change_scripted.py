"""The scripted password change needs an answer it can read (Refs #3356).

``auth-bootstrap.js`` submits the form with ``fetch`` and deletes the offline
data once the password is changed: unsent entries, taken persons, the key. A
browser hides where a redirect leads, and several redirects change nothing. So
only status 204 says that the password was changed. What the script does with
it: ``tests/js/password-change-redirect.test.mjs``.
"""

import pytest
from django.test import override_settings
from django.urls import reverse

from core.models import AuditLog, EncryptedTOTPDevice, User
from tests.test_demo_guard import DEMO_REFUSAL, _demo_guard_settings

pytestmark = pytest.mark.django_db

PATH = "/password-change/"
OLD = "testpass123"
NEW = "Scripted-Passphrase-3356"
SCRIPTED = {"X-Scripted-Submit": "1"}


@pytest.fixture
def signed_in(client, staff_user):
    User.objects.filter(pk=staff_user.pk).update(offline_key_salt="salt-before")
    client.force_login(staff_user)
    return client


def _submit(browser, headers=SCRIPTED, old=OLD, **extra):
    data = {"old_password": old, "new_password1": NEW, "new_password2": NEW}
    return browser.post(PATH, data, headers=headers, **extra)


def _is_unchanged(account):
    stored = User.objects.get(pk=account.pk)
    revoked = AuditLog.objects.filter(action=AuditLog.Action.CREDENTIALS_REVOKED).exists()
    return stored.check_password(OLD) and stored.offline_key_salt == "salt-before" and not revoked


def test_a_changed_password_is_answered_with_204(signed_in, staff_user):
    response = _submit(signed_in)

    assert (response.status_code, response.content) == (204, b"")
    assert "Location" not in response
    stored = User.objects.get(pk=staff_user.pk)
    assert (stored.check_password(NEW), stored.offline_key_salt) == (True, "")
    # The session goes on, so the script can fetch the new salt.
    assert signed_in.post(reverse("offline_key_salt")).status_code == 200


@pytest.mark.parametrize("headers", [{}, {"X-Scripted-Submit": "0"}])
def test_a_native_submit_is_still_redirected(signed_in, staff_user, headers):
    response = _submit(signed_in, headers)

    assert (response.status_code, response["Location"]) == (302, "/")
    assert User.objects.get(pk=staff_user.pk).check_password(NEW)


def test_a_refused_form_is_shown_again(signed_in, staff_user):
    response = _submit(signed_in, old="wrong")

    assert response.status_code == 200
    assert "Das alte Passwort war falsch." in response.content.decode()
    assert _is_unchanged(staff_user)


class TestARedirectChangesNothing:
    """Opening the page afterwards leads where the redirect would have led."""

    @staticmethod
    def _assert_redirected(browser, response, target):
        assert response.status_code == 302
        assert response["Location"].startswith(target)
        assert browser.get(PATH)["Location"].startswith(target)

    def test_an_ended_session(self, signed_in, staff_user):
        signed_in.session.flush()

        self._assert_redirected(signed_in, _submit(signed_in), reverse("login"))
        assert signed_in.get(PATH)["Location"].endswith("?next=/password-change/")
        assert _is_unchanged(staff_user)

    def test_a_session_signed_out_by_a_new_password(self, signed_in, staff_user):
        other = User.objects.get(pk=staff_user.pk)
        other.revoke_sessions()
        other.save(update_fields=["password"])

        self._assert_redirected(signed_in, _submit(signed_in), reverse("login"))
        assert _is_unchanged(staff_user)

    def test_a_missing_second_factor(self, signed_in, staff_user):
        EncryptedTOTPDevice.objects.create(user=staff_user, name="Authenticator", confirmed=True)

        self._assert_redirected(signed_in, _submit(signed_in), reverse("mfa_verify"))
        assert _is_unchanged(staff_user)

    def test_the_demo_shows_its_refusal_on_the_page(self, signed_in, staff_user):
        with override_settings(DEMO_MODE=True, **_demo_guard_settings()):
            response = _submit(signed_in, HTTP_REFERER=PATH)
            page = signed_in.get(PATH)

        assert (response.status_code, response["Location"]) == (302, PATH)
        assert page.status_code == 200
        assert page.content.decode().count(DEMO_REFUSAL) == 1
        assert _is_unchanged(staff_user)
