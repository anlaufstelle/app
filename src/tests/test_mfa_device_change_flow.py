"""Reachable device replacement and safe post-sudo confirmation."""

import json
import re
from urllib.parse import parse_qs, urlsplit

import pytest
from django.contrib.sessions.models import Session
from django.test import Client
from django_otp.oath import totp
from django_otp.plugins.otp_static.models import StaticToken

from core.models import AuditLog, EncryptedTOTPDevice
from core.services.security import generate_backup_codes, verify_backup_code
from core.services.security.mfa import _hash_code
from core.services.user_access import reset_user_mfa

pytestmark = pytest.mark.django_db
CHANGE_URL = "/mfa/change-device/"
SETUP_URL = "/mfa/setup/"
CODES_URL = "/mfa/backup-codes/"
SETTINGS_URL = "/mfa/settings/"
NOT_CHANGED = "Der zweite Faktor wurde nicht geändert."


def _token(device):
    return f"{totp(device.bin_key, step=device.step, t0=device.t0, digits=device.digits):0{device.digits}d}"


def _verified(client, user):
    client.force_login(user)
    session = client.session
    session["mfa_verified"] = True
    session.save()


def test_settings_offer_device_replacement(client, staff_user):
    EncryptedTOTPDevice.objects.create(user=staff_user, confirmed=True)
    _verified(client, staff_user)
    response = client.get("/mfa/settings/")
    assert response.status_code == 200
    assert b'href="/mfa/change-device/"' in response.content
    assert "Neues Gerät einrichten" in response.content.decode()


@pytest.mark.parametrize("factor", ["totp", "backup"])
def test_device_change_requires_sudo_and_replaces_only_after_ack(client, staff_user, settings, factor):
    settings.SUDO_MODE_ENABLED = True
    old = EncryptedTOTPDevice.objects.create(user=staff_user, name="old", confirmed=True)
    codes = generate_backup_codes(staff_user)
    _verified(client, staff_user)
    response = client.get(CHANGE_URL)
    assert response.status_code == 302
    assert parse_qs(urlsplit(response.url).query)["next"] == [CHANGE_URL]
    assert not EncryptedTOTPDevice.objects.filter(user=staff_user, confirmed=False).exists()
    sudo = client.post(
        "/sudo/",
        {"password": "testpass123", "otp_token": codes[0] if factor == "backup" else _token(old), "next": CHANGE_URL},
    )
    assert sudo.status_code == 302
    page = client.get(sudo.url)
    assert page.status_code == 200
    pending = EncryptedTOTPDevice.objects.get(user=staff_user, confirmed=False)
    assert pending.pk != old.pk
    assert EncryptedTOTPDevice.objects.filter(pk=old.pk, confirmed=True).exists()
    other = EncryptedTOTPDevice.objects.create(user=staff_user, name="other-old", confirmed=True)
    response = client.post(CHANGE_URL, {"token": _token(pending)})
    assert response.status_code == 302
    assert response.url == "/mfa/backup-codes/"
    assert EncryptedTOTPDevice.objects.filter(pk__in=[old.pk, other.pk], confirmed=True).count() == 2
    rejected = client.post(response.url)
    assert rejected.status_code == 200
    assert EncryptedTOTPDevice.objects.filter(pk=old.pk).exists()
    finished = client.post(response.url, {"confirm_saved": "on"})
    assert finished.status_code == 302
    assert list(EncryptedTOTPDevice.objects.filter(user=staff_user, confirmed=True).values_list("pk", flat=True)) == [
        pending.pk
    ]
    assert client.session["mfa_verified"] is True
    assert client.session["otp_device_id"] == pending.persistent_id
    entry = AuditLog.objects.get(user=staff_user, action=AuditLog.Action.MFA_ENABLED)
    assert entry.facility_id == staff_user.facility_id
    assert entry.detail == {"event": "mfa_setup_confirmed", "count": 2, "sessions_revoked": True}
    assert verify_backup_code(staff_user, codes[1], require_confirmed_factor=False) is False


@pytest.mark.parametrize("method", ["get", "post"])
def test_device_change_rejects_unverified_session(client, staff_user, method, settings):
    settings.SUDO_MODE_ENABLED = True
    old = EncryptedTOTPDevice.objects.create(user=staff_user, confirmed=True)
    client.force_login(staff_user)
    response = getattr(client, method)(CHANGE_URL)
    assert response.status_code == 302
    assert response.url == "/mfa/verify/"
    assert list(EncryptedTOTPDevice.objects.filter(user=staff_user).values_list("pk", flat=True)) == [old.pk]


@pytest.mark.parametrize("method", ["get", "post"])
def test_disable_returns_to_confirmation_after_sudo(client, staff_user, settings, method):
    settings.SUDO_MODE_ENABLED = True
    old = EncryptedTOTPDevice.objects.create(user=staff_user, confirmed=True)
    code = generate_backup_codes(staff_user)[0]
    _verified(client, staff_user)
    start = getattr(client, method)("/mfa/disable/")
    assert start.status_code == 302
    sudo = client.post("/sudo/", {"password": "testpass123", "otp_token": code, "next": "/mfa/disable/"})
    assert sudo.status_code == 302
    confirmation = client.get(sudo.url)
    assert confirmation.status_code == 200
    assert b'action="/mfa/disable/"' in confirmation.content
    assert EncryptedTOTPDevice.objects.filter(pk=old.pk).exists()
    result = client.post("/mfa/disable/")
    assert result.status_code == 302
    assert not EncryptedTOTPDevice.objects.filter(user=staff_user).exists()
    assert AuditLog.objects.filter(user=staff_user, action=AuditLog.Action.MFA_DISABLED).count() == 1


@pytest.mark.parametrize("token", ["wrong", ""])
def test_wrong_or_missing_existing_factor_never_grants_device_change(client, staff_user, settings, token):
    settings.SUDO_MODE_ENABLED = True
    old = EncryptedTOTPDevice.objects.create(user=staff_user, confirmed=True)
    _verified(client, staff_user)
    response = client.post("/sudo/", {"password": "testpass123", "otp_token": token, "next": CHANGE_URL})
    assert response.status_code == 403
    assert client.session.get("sudo_until") is None
    assert EncryptedTOTPDevice.objects.filter(user=staff_user).count() == 1
    assert EncryptedTOTPDevice.objects.filter(pk=old.pk).exists()


@pytest.mark.parametrize("method", ["get", "post"])
def test_device_change_requires_password_authentication(client, method):
    response = getattr(client, method)(CHANGE_URL)
    assert response.status_code == 302
    assert urlsplit(response.url).path == "/login/"


def test_device_change_inherits_post_rate_limit(client, staff_user, ratelimit_enabled):
    EncryptedTOTPDevice.objects.create(user=staff_user, confirmed=True)
    _verified(client, staff_user)
    for _ in range(10):
        response = client.post(CHANGE_URL, {"token": "invalid"})
        assert response.status_code == 200
    response = client.post(CHANGE_URL, {"token": "invalid"})
    assert response.status_code == 429
    assert EncryptedTOTPDevice.objects.filter(user=staff_user, confirmed=True).count() == 1
    assert not AuditLog.objects.filter(user=staff_user, action=AuditLog.Action.MFA_ENABLED).exists()


def _stored(user):
    return set(StaticToken.objects.filter(device__user=user).values_list("token", flat=True))


def _digests(codes):
    return {_hash_code(code) for code in codes}


def _entries(user, action):
    return AuditLog.objects.filter(user=user, action=action)


def _shown_codes(browser):
    page = browser.get(CODES_URL)
    assert page.status_code == 200
    codes = re.findall(r'select-all">([A-Za-z0-9_-]{22})</li>', page.content.decode())
    assert len(codes) == 10
    return codes


def _pending(user):
    return EncryptedTOTPDevice.objects.get(user=user, confirmed=False)


def _confirm_new_device(browser, user, url=CHANGE_URL):
    """Start a setup and enter a valid code of the new device; return that device."""
    assert browser.get(url).status_code == 200
    pending = _pending(user)
    response = browser.post(url, {"token": _token(pending)})
    assert (response.status_code, response.url) == (302, CODES_URL)
    return pending


def _leave_the_page(browser, user):
    browser.get(SETTINGS_URL)


def _sign_out(browser, user):
    assert browser.post("/logout/").status_code == 302


def _session_expires(browser, user):
    Session.objects.filter(pk=browser.session.session_key).delete()


def _try_again(browser, user):
    assert browser.get(CHANGE_URL).status_code == 200
    # The secret stays the same within the session, but a code counts once.
    EncryptedTOTPDevice.objects.filter(user=user, confirmed=False).update(last_t=-1)
    assert browser.post(CHANGE_URL, {"token": _token(_pending(user))}).url == CODES_URL


def _try_again_elsewhere(browser, user):
    other = Client()
    _verified(other, user)
    _confirm_new_device(other, user)


def _submit_without_the_confirmation(browser, user):
    assert browser.post(CODES_URL).status_code == 200


class TestAnUnfinishedDeviceChange:
    """Until the new codes are acknowledged, the old device and the old codes stay valid."""

    @pytest.fixture
    def account(self, client, staff_user, settings):
        settings.SUDO_MODE_ENABLED = False
        self.old = EncryptedTOTPDevice.objects.create(user=staff_user, name="old", confirmed=True)
        self.old_codes = generate_backup_codes(staff_user)
        _verified(client, staff_user)
        return staff_user

    def _assert_nothing_changed(self, user):
        assert _stored(user) == _digests(self.old_codes)
        confirmed = EncryptedTOTPDevice.objects.filter(user=user, confirmed=True)
        assert list(confirmed.values_list("pk", flat=True)) == [self.old.pk]
        assert not _entries(user, AuditLog.Action.BACKUP_CODES_GENERATED).exists()
        assert not _entries(user, AuditLog.Action.MFA_ENABLED).exists()

    @pytest.mark.parametrize(
        "abandon",
        [
            _leave_the_page,
            _sign_out,
            _session_expires,
            _try_again,
            _try_again_elsewhere,
            _submit_without_the_confirmation,
        ],
    )
    def test_keeps_the_old_device_and_the_old_codes(self, client, account, abandon):
        _confirm_new_device(client, account)
        new_codes = _shown_codes(client)

        abandon(client, account)

        self._assert_nothing_changed(account)
        assert not _stored(account) & _digests(new_codes)
        # The old factor still works at the sign-in: the code of the device and a backup code.
        for data in ({"token": _token(self.old)}, {"mode": "backup", "token": self.old_codes[0]}):
            browser = Client()
            browser.force_login(account)
            assert browser.post("/mfa/verify/", data).status_code == 302
            assert browser.session["mfa_verified"] is True

    def test_the_new_codes_are_only_in_the_session_and_encrypted(self, client, account):
        _confirm_new_device(client, account)
        new_codes = _shown_codes(client)

        self._assert_nothing_changed(account)
        session = json.dumps(dict(client.session))
        assert not [code for code in new_codes if code in session]
        details = json.dumps(list(AuditLog.objects.values_list("detail", flat=True)))
        assert not [code for code in new_codes if code in details]

    def test_the_page_says_which_codes_are_valid(self, client, account):
        _confirm_new_device(client, account)
        note = "Bis dahin gelten deine bisherigen Backup-Codes."
        assert note in client.get(CODES_URL).content.decode()
        assert note in client.post(CODES_URL).content.decode()

    def test_the_acknowledgement_replaces_device_and_codes_together(self, client, account):
        pending = _confirm_new_device(client, account)
        new_codes = _shown_codes(client)

        response = client.post(CODES_URL, {"confirm_saved": "on"})

        assert (response.status_code, response.url) == (302, SETTINGS_URL)
        assert _stored(account) == _digests(new_codes)
        assert list(EncryptedTOTPDevice.objects.filter(user=account).values_list("pk", flat=True)) == [pending.pk]
        entry = _entries(account, AuditLog.Action.BACKUP_CODES_GENERATED).get()
        assert entry.detail == {"count": 10}
        assert (entry.facility_id, entry.target_type, entry.target_id) == (
            account.facility_id,
            "User",
            str(account.pk),
        )
        assert entry.ip_address == "127.0.0.1"
        assert verify_backup_code(account, new_codes[0], require_confirmed_factor=False)
        # Nothing of the ceremony is left to be submitted a second time.
        assert not [key for key in dict(client.session) if key.startswith("mfa_") and key != "mfa_verified"]
        assert client.post(CODES_URL, {"confirm_saved": "on"}).url == SETTINGS_URL
        assert _stored(account) == _digests(new_codes[1:])

    def test_the_second_attempt_installs_the_codes_shown_last(self, client, account):
        _confirm_new_device(client, account)
        first_codes = _shown_codes(client)
        _try_again(client, account)
        second_codes = _shown_codes(client)

        client.post(CODES_URL, {"confirm_saved": "on"})

        assert set(first_codes).isdisjoint(second_codes)
        assert _stored(account) == _digests(second_codes)
        assert _entries(account, AuditLog.Action.BACKUP_CODES_GENERATED).count() == 1

    @pytest.mark.parametrize("action", [AuditLog.Action.BACKUP_CODES_GENERATED, AuditLog.Action.MFA_ENABLED])
    def test_a_failure_at_the_end_undoes_everything(self, client, account, monkeypatch, action):
        _confirm_new_device(client, account)
        new_codes = _shown_codes(client)
        original_save = AuditLog.save

        def fail_for_the_action(entry, *args, **kwargs):
            if entry.action == action:
                raise RuntimeError("audit unavailable")
            return original_save(entry, *args, **kwargs)

        with monkeypatch.context() as fault:
            fault.setattr(AuditLog, "save", fail_for_the_action)
            assert client.post(CODES_URL, {"confirm_saved": "on"}).url == CODES_URL

        self._assert_nothing_changed(account)
        assert _shown_codes(client) == new_codes
        assert client.post(CODES_URL, {"confirm_saved": "on"}).url == SETTINGS_URL
        assert _stored(account) == _digests(new_codes)

    def test_an_overtaken_acknowledgement_changes_nothing_and_says_so(self, client, account):
        """Another session of the account has started a device change since."""
        _confirm_new_device(client, account)
        _try_again_elsewhere(client, account)

        response = client.post(CODES_URL, {"confirm_saved": "on"}, follow=True)

        self._assert_nothing_changed(account)
        assert response.redirect_chain[-1][0] == SETTINGS_URL
        assert NOT_CHANGED in response.content.decode()

    def test_renewing_the_codes_ends_it(self, client, account, backup_regeneration_data):
        """Acknowledging the renewed codes must neither replace the device nor store the codes again."""
        _confirm_new_device(client, account)
        renewal = client.post("/mfa/backup-codes/regenerate/", backup_regeneration_data(account, _token(self.old)))
        assert renewal.url == CODES_URL
        renewed = _shown_codes(client)
        assert "Einrichtung abschließen" not in client.get(CODES_URL).content.decode()
        assert verify_backup_code(account, renewed[0], require_confirmed_factor=False)

        assert client.post(CODES_URL, {"confirm_saved": "on"}).url == SETTINGS_URL

        assert _stored(account) == _digests(renewed[1:])
        confirmed = EncryptedTOTPDevice.objects.filter(user=account, confirmed=True)
        assert list(confirmed.values_list("pk", flat=True)) == [self.old.pk]

    def test_a_reset_by_the_administration_ends_it(self, client, account, admin_user):
        _confirm_new_device(client, account)

        assert reset_user_mfa(account, actor=admin_user).backup_codes == 10

        response = client.post(CODES_URL, {"confirm_saved": "on"})
        assert response.url.startswith("/login/")
        assert not _stored(account)
        assert not EncryptedTOTPDevice.objects.filter(user=account).exists()
        assert not _entries(account, AuditLog.Action.BACKUP_CODES_GENERATED).exists()


def test_an_account_with_a_passkey_only_keeps_its_codes_until_the_acknowledgement(client, staff_user, settings):
    from django_otp_webauthn.models import WebAuthnCredential

    settings.SUDO_MODE_ENABLED = False
    passkey = WebAuthnCredential.objects.create(
        user=staff_user,
        name="key",
        confirmed=True,
        credential_id=b"cred-3365",
        public_key=b"pubkey-bytes",
        aaguid="00000000-0000-0000-0000-000000000000",
        sign_count=0,
    )
    old_codes = generate_backup_codes(staff_user)
    _verified(client, staff_user)

    _confirm_new_device(client, staff_user, SETUP_URL)
    new_codes = _shown_codes(client)
    assert _stored(staff_user) == _digests(old_codes)
    client.post(CODES_URL, {"confirm_saved": "on"})

    assert _stored(staff_user) == _digests(new_codes)
    assert WebAuthnCredential.objects.filter(pk=passkey.pk, confirmed=True).exists()


def test_the_first_setup_stores_its_codes_with_the_first_code(client, staff_user):
    """Without a confirmed factor there is nothing to preserve; the first setup works as before."""
    client.force_login(staff_user)
    _confirm_new_device(client, staff_user, SETUP_URL)
    codes = _shown_codes(client)
    assert "Bis dahin gelten deine bisherigen Backup-Codes." not in client.get(CODES_URL).content.decode()
    assert _stored(staff_user) == _digests(codes)
    assert _entries(staff_user, AuditLog.Action.BACKUP_CODES_GENERATED).get().detail == {"count": 10}
    # A code can already unlock the account; the completion must not make it valid again.
    assert verify_backup_code(staff_user, codes[0], require_confirmed_factor=False)

    assert client.post(CODES_URL, {"confirm_saved": "on"}).url == SETTINGS_URL

    assert _stored(staff_user) == _digests(codes[1:])
    assert _entries(staff_user, AuditLog.Action.BACKUP_CODES_GENERATED).count() == 1
