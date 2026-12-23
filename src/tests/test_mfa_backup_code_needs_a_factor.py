"""A backup code counts only next to a confirmed second factor (Refs #3365).

The first setup stores its codes with the first valid code of the new device;
the device is confirmed later, when the person acknowledges the codes. Whoever
leaves in between has codes but no second factor. Such a code must not unlock
the account, and the answer must not tell it from a wrong one.
"""

import re

import pytest
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django_otp.oath import totp
from django_otp.plugins.otp_static.models import StaticDevice
from django_otp_webauthn.models import WebAuthnCredential

from core.models import AuditLog, EncryptedTOTPDevice
from core.services.audit import audit_event
from core.services.security import LOCKOUT_THRESHOLD, generate_backup_codes, is_locked, remaining_backup_codes

pytestmark = pytest.mark.django_db
A = AuditLog.Action
CODES_URL = "/mfa/backup-codes/"
SETUP_URL = "/mfa/setup/"
UNLOCK_URL = "/account/recovery/backup-code/"
WRONG_CODE = "A" * 22


@pytest.fixture
def unfinished(client, staff_user):
    """The codes of a first setup whose last step is still open in ``client``."""
    client.force_login(staff_user)
    client.get(SETUP_URL)
    device = EncryptedTOTPDevice.objects.get(user=staff_user, confirmed=False)
    assert client.post(SETUP_URL, {"token": f"{totp(device.bin_key):06d}"}).url == CODES_URL
    return client.get(CODES_URL).context["codes"]


def _passkey(user, *, confirmed):
    return WebAuthnCredential.objects.create(
        user=user,
        name="key",
        confirmed=confirmed,
        credential_id=b"cred-3365",
        public_key=b"pubkey-bytes",
        aaguid="00000000-0000-0000-0000-000000000000",
        sign_count=0,
    )


def _lock(user):
    for _ in range(LOCKOUT_THRESHOLD):
        audit_event(A.LOGIN_FAILED, user=user, facility=user.facility)
    assert is_locked(user)


def _unlock(user, code):
    """Try to unlock the account from a browser that is not signed in."""
    return Client().post(UNLOCK_URL, {"username": user.username, "backup_code": code})


def _page(response, code):
    """The page without the entered code and the form token."""
    html = response.content.decode().replace(code, "")
    return re.sub(r'name="csrfmiddlewaretoken" value="[^"]*"', "", html)


def _assert_refused(user, response):
    assert response.status_code == 200
    assert "Code ungültig oder Konto nicht gefunden." in response.content.decode()
    assert is_locked(user)
    assert remaining_backup_codes(user) == 10
    assert not AuditLog.objects.filter(user=user, action__in=[A.LOGIN_UNLOCK, A.BACKUP_CODES_USED]).exists()


def test_a_code_of_an_unfinished_first_setup_does_not_unlock(staff_user, unfinished):
    _lock(staff_user)

    response = _unlock(staff_user, unfinished[0])

    _assert_refused(staff_user, response)
    assert _page(response, unfinished[0]) == _page(_unlock(staff_user, WRONG_CODE), WRONG_CODE)
    device = StaticDevice.objects.get(user=staff_user)
    assert (device.throttling_failure_count, device.last_used_at) == (0, None)


def test_the_same_code_unlocks_once_the_setup_is_finished(client, staff_user, unfinished):
    _lock(staff_user)
    assert _unlock(staff_user, unfinished[0]).status_code == 200

    client.post(CODES_URL, {"confirm_saved": "on"})

    assert _unlock(staff_user, unfinished[0]).url == "/login/?recovered=1"
    assert not is_locked(staff_user)
    assert remaining_backup_codes(staff_user) == 9


def test_the_code_causes_the_same_statements_as_a_wrong_one(staff_user, unfinished):
    """The number and the kind of statements must not tell a stored code from a wrong one."""

    def statements(code):
        with CaptureQueriesContext(connection) as queries:
            _unlock(staff_user, code)
        return [re.sub(r"'[^']*'|s\d+_x\d+", "?", query["sql"]) for query in queries]

    assert statements(unfinished[0]) == statements(WRONG_CODE)


def test_the_code_counts_as_a_failed_attempt(staff_user, unfinished, ratelimit_enabled):
    _lock(staff_user)
    answers = [_unlock(staff_user, code).status_code for code in unfinished[:6]]
    assert answers == [200] * 5 + [429]


@pytest.mark.parametrize("factor", ["unconfirmed authenticator", "unconfirmed passkey", "factor of another account"])
def test_only_a_confirmed_factor_of_the_account_counts(staff_user, admin_user, factor):
    if factor == "unconfirmed authenticator":
        EncryptedTOTPDevice.objects.create(user=staff_user, name="app", confirmed=False)
    elif factor == "unconfirmed passkey":
        _passkey(staff_user, confirmed=False)
    else:
        EncryptedTOTPDevice.objects.create(user=admin_user, name="app", confirmed=True)
        _passkey(admin_user, confirmed=True)
    code = generate_backup_codes(staff_user)[0]
    _lock(staff_user)

    _assert_refused(staff_user, _unlock(staff_user, code))


@pytest.mark.parametrize("factor", ["authenticator", "passkey"])
def test_either_confirmed_factor_is_enough(staff_user, factor):
    if factor == "authenticator":
        EncryptedTOTPDevice.objects.create(user=staff_user, name="app", confirmed=True)
    else:
        _passkey(staff_user, confirmed=True)
    code = generate_backup_codes(staff_user)[0]
    _lock(staff_user)

    assert _unlock(staff_user, code).url == "/login/?recovered=1"
    assert not is_locked(staff_user)


@pytest.mark.parametrize(
    ("route", "data"),
    [
        ("mfa_verify", {"mode": "backup"}),
        ("mfa_backup_codes_regenerate", {"password": "testpass123", "confirm_regeneration": "on"}),
    ],
)
def test_the_signed_in_ways_lead_back_to_the_setup(client, staff_user, unfinished, route, data):
    """Sign-in and renewal ask for the authenticator themselves and leave the code alone."""
    response = client.post(reverse(route), {**data, "token": unfinished[0]})

    assert (response.status_code, response.url) == (302, SETUP_URL)
    assert not client.session.get("mfa_verified")
    assert remaining_backup_codes(staff_user) == 10


def test_the_sudo_page_neither_asks_for_a_code_nor_uses_it(client, staff_user, unfinished):
    page = client.get(reverse("sudo_mode"))
    assert page.context["needs_otp"] is False

    data = {"password": "wrong-password", "otp_token": unfinished[0]}
    assert client.post(reverse("sudo_mode"), data).status_code == 403
    assert client.post(reverse("sudo_mode"), {**data, "password": "testpass123"}).status_code == 302
    assert remaining_backup_codes(staff_user) == 10


def test_the_settings_page_offers_no_codes_after_an_unfinished_setup(client, staff_user, unfinished):
    html = client.get("/mfa/settings/").content.decode()

    assert "Zwei-Faktor-Authentifizierung ist derzeit nicht aktiv." in html
    assert "backup-codes" not in html
    assert "Backup-Code" not in html
