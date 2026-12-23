"""Turning off the second factor ends its backup codes as well (Refs #3365).

A backup code unlocks an account without a sign-in. It must not outlive the
factor it belongs to: whoever finds an old printout could otherwise unlock an
account that has not used a second factor for a long time.
"""

import json

import pytest
from django.test import Client
from django.urls import reverse
from django_otp.oath import totp
from django_otp.plugins.otp_static.models import StaticDevice, StaticToken
from django_otp_webauthn.models import WebAuthnCredential

from core.models import AuditLog, EncryptedTOTPDevice
from core.services.audit import audit_event
from core.services.security import LOCKOUT_THRESHOLD, generate_backup_codes, is_locked, verify_backup_code

pytestmark = pytest.mark.django_db
A = AuditLog.Action
CODES_URL = "/mfa/backup-codes/"
DISABLE_URL = "/mfa/disable/"
SETTINGS_URL = "/mfa/settings/"


@pytest.fixture
def account(client, staff_user, settings):
    """Signed in with a verified second factor that is not mandatory."""
    settings.SUDO_MODE_ENABLED = False
    client.force_login(staff_user)
    session = client.session
    session["mfa_verified"] = True
    session.save()
    return staff_user


def _authenticator(user):
    return EncryptedTOTPDevice.objects.create(user=user, name="app", confirmed=True)


def _passkey(user, credential_id=b"cred-3365"):
    return WebAuthnCredential.objects.create(
        user=user,
        name="key",
        confirmed=True,
        credential_id=credential_id,
        public_key=b"pubkey-bytes",
        aaguid="00000000-0000-0000-0000-000000000000",
        sign_count=0,
    )


def _unlock(user, code):
    """Lock the account and try to unlock it with *code* from a browser that is not signed in."""
    for _ in range(LOCKOUT_THRESHOLD):
        audit_event(A.LOGIN_FAILED, user=user, facility=user.facility)
    assert is_locked(user)
    return Client().post(reverse("core:lockout_recovery_backup_code"), {"username": user.username, "backup_code": code})


def _tokens(user):
    return StaticToken.objects.filter(device__user=user)


@pytest.mark.parametrize("factor", [_authenticator, _passkey], ids=["authenticator", "passkey"])
def test_an_old_code_no_longer_unlocks_the_account(client, account, factor):
    factor(account)
    codes = generate_backup_codes(account)
    assert client.post(DISABLE_URL).url == SETTINGS_URL

    response = _unlock(account, codes[0])

    assert response.status_code == 200
    assert "Code ungültig" in response.content.decode()
    assert is_locked(account)
    assert not StaticDevice.objects.filter(user=account).exists()
    assert not AuditLog.objects.filter(user=account, action__in=[A.LOGIN_UNLOCK, A.BACKUP_CODES_USED]).exists()


def test_the_entry_holds_the_number_of_removed_codes_and_no_code(client, account, admin_user):
    _authenticator(account)
    codes = generate_backup_codes(account)
    other_codes = generate_backup_codes(admin_user)
    assert verify_backup_code(account, codes[0], require_confirmed_factor=False)
    digests = list(_tokens(account).values_list("token", flat=True))

    client.post(DISABLE_URL)

    entry = AuditLog.objects.get(user=account, action=A.MFA_DISABLED)
    assert entry.detail == {
        "event": "mfa_disabled",
        "passkeys_removed": 0,
        "backup_codes_removed": 9,
        "sessions_revoked": True,
    }
    details = json.dumps(list(AuditLog.objects.values_list("detail", flat=True)))
    assert not [secret for secret in codes + digests if secret in details]
    assert _tokens(admin_user).count() == len(other_codes)


def test_a_failing_audit_entry_undoes_everything(client, account, monkeypatch):
    device, passkey = _authenticator(account), _passkey(account)
    codes = generate_backup_codes(account)
    before = set(_tokens(account).values_list("token", flat=True))
    original_save = AuditLog.save

    def fail_for_the_action(entry, *args, **kwargs):
        if entry.action == A.MFA_DISABLED:
            raise RuntimeError("audit unavailable")
        return original_save(entry, *args, **kwargs)

    with monkeypatch.context() as fault:
        fault.setattr(AuditLog, "save", fail_for_the_action)
        response = client.post(DISABLE_URL, follow=True)

    assert "Der zweite Faktor wurde nicht geändert." in response.content.decode()
    assert EncryptedTOTPDevice.objects.filter(pk=device.pk).exists()
    assert WebAuthnCredential.objects.filter(pk=passkey.pk).exists()
    assert set(_tokens(account).values_list("token", flat=True)) == before
    assert _unlock(account, codes[0]).status_code == 302


def test_an_open_device_change_ends_with_it(client, account):
    """The codes shown for the new device were never valid; nothing may offer them any longer."""
    _authenticator(account)
    generate_backup_codes(account)
    change = reverse("mfa_device_change")
    client.get(change)
    pending = EncryptedTOTPDevice.objects.get(user=account, confirmed=False)
    assert client.post(change, {"token": f"{totp(pending.bin_key):06d}"}).url == CODES_URL
    assert len(client.get(CODES_URL).context["codes"]) == 10

    client.post(DISABLE_URL)

    assert not [key for key in dict(client.session) if key.startswith("mfa_")]
    for response in (client.get(CODES_URL), client.post(CODES_URL, {"confirm_saved": "on"})):
        assert (response.status_code, response.url) == (302, SETTINGS_URL)
    assert not EncryptedTOTPDevice.objects.filter(user=account).exists()
    assert not StaticDevice.objects.filter(user=account).exists()
    # A new setup starts from the beginning.
    assert client.get("/mfa/setup/").status_code == 200


def test_the_confirmation_page_names_the_codes(client, account):
    _authenticator(account)
    text = "Damit entfernst du deine Authenticator-Geräte, Passkeys und Backup-Codes."
    assert text in client.get(DISABLE_URL).content.decode()


@pytest.mark.parametrize("remaining", [_authenticator, lambda user: _passkey(user, b"cred-other")])
def test_the_codes_stay_valid_while_another_factor_remains(client, account, remaining):
    remaining(account)
    passkey = _passkey(account)
    codes = generate_backup_codes(account)

    client.post(reverse("mfa_passkey_delete", args=[passkey.pk]))

    assert not WebAuthnCredential.objects.filter(pk=passkey.pk).exists()
    assert _tokens(account).count() == 10
    assert _unlock(account, codes[0]).status_code == 302


def test_the_last_factor_cannot_be_removed_on_its_own(client, account):
    """Only turning off the second factor ends it, and that removes the codes."""
    passkey = _passkey(account)
    generate_backup_codes(account)

    client.post(reverse("mfa_passkey_delete", args=[passkey.pk]))

    assert WebAuthnCredential.objects.filter(pk=passkey.pk).exists()
    assert _tokens(account).count() == 10
