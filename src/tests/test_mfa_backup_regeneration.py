"""Fresh MFA and last-code recovery for replacing an account's backup codes."""

import re
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import timedelta
from threading import Barrier
from unittest.mock import patch

import pytest
from django.db import close_old_connections
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import salted_hmac
from django_otp.oath import totp
from django_otp.plugins.otp_static.models import StaticToken

from core.models import AuditLog, EncryptedTOTPDevice
from core.services.security import generate_backup_codes
from core.services.security.mfa import _hash_code, has_backup_recovery_proof
from core.services.security.mfa_session import mfa_completion_session

pytestmark = pytest.mark.django_db

_REGENERATE = "/mfa/backup-codes/regenerate/"
_PASSWORD = "testpass123"
_CONFIRM = {"password": _PASSWORD, "confirm_regeneration": "on"}
_CONTINUE = {**_CONFIRM, "method": "last_backup"}


@pytest.fixture
def recovery_account(staff_user):
    staff_user.email = "recovery@example.invalid"
    staff_user.save(update_fields=["email"])
    device = EncryptedTOTPDevice.objects.create(user=staff_user, name="test", confirmed=True)
    return staff_user, device, generate_backup_codes(staff_user)


def _verified(client, user):
    client.force_login(user)
    session = client.session
    session["mfa_verified"] = True
    session.save()


def _stored(user):
    return set(StaticToken.objects.filter(device__user=user).values_list("token", flat=True))


def _last_code(user, codes):
    StaticToken.objects.filter(device__user=user).exclude(token=_hash_code(codes[-1])).delete()
    return codes[-1]


def _login_with_last_code(client, user, codes):
    client.force_login(user)
    original_session_key = client.session.session_key
    response = client.post("/mfa/verify/", {"mode": "backup", "token": _last_code(user, codes)})
    assert response.status_code == 302
    assert client.session.session_key != original_session_key
    assert not _stored(user)


@pytest.mark.parametrize(
    "fields",
    [{"password": _PASSWORD}, {"confirm_regeneration": "on"}, {**_CONFIRM, "password": "wrong-password"}],
)
def test_valid_totp_requires_password_and_confirmation(client, recovery_account, fields):
    user, device, _codes = recovery_account
    _verified(client, user)
    before = _stored(user)
    payload = {**fields, "token": f"{totp(device.bin_key):06d}"}

    response = client.post(_REGENERATE, payload)

    assert response.url == "/mfa/settings/"
    assert _stored(user) == before


def test_backup_code_regenerates_and_sends_a_secret_free_notification(
    client, recovery_account, django_capture_on_commit_callbacks
):
    user, _device, codes = recovery_account
    _verified(client, user)
    last = _last_code(user, codes)
    old_key = client.session.session_key
    with patch("core.views.mfa.send_mail") as send, django_capture_on_commit_callbacks(execute=True):
        response = client.post(_REGENERATE, {"password": _PASSWORD, "confirm_regeneration": "on", "token": last})

    assert response.url == "/mfa/backup-codes/"
    assert client.session.session_key != old_key
    assert len(_stored(user)) == 10 and _hash_code(last) not in _stored(user)
    assert AuditLog.objects.filter(user=user, action=AuditLog.Action.BACKUP_CODES_USED).count() == 1
    assert AuditLog.objects.filter(user=user, action=AuditLog.Action.BACKUP_CODES_REGENERATED).count() == 1
    send.assert_called_once()
    assert "recovery@example.invalid" in str(send.call_args)
    assert last not in str(send.call_args)


@pytest.mark.parametrize("failure", ["generate", "prepare"])
def test_post_consume_failure_cannot_restore_the_used_code(client, recovery_account, failure):
    user, _device, codes = recovery_account
    _verified(client, user)
    original_key = client.session.session_key
    target = (
        "core.views.mfa.generate_backup_codes"
        if failure == "generate"
        else "core.services.security.mfa_session._PreparedSession.prepare"
    )
    with patch(target, side_effect=RuntimeError("test failure")):
        response = client.post(_REGENERATE, {"password": _PASSWORD, "confirm_regeneration": "on", "token": codes[0]})

    assert response.url == "/mfa/settings/"
    assert client.session.session_key == original_key
    assert _stored(user) == {_hash_code(code) for code in codes[1:]}
    assert AuditLog.objects.filter(user=user, action=AuditLog.Action.BACKUP_CODES_USED).count() == 1
    assert not AuditLog.objects.filter(user=user, action=AuditLog.Action.BACKUP_CODES_REGENERATED).exists()


def test_consumed_code_cannot_be_reused_in_any_verification_flow(client, recovery_account, settings):
    settings.OTP_STATIC_THROTTLE_FACTOR = 0
    settings.SUDO_MODE_ENABLED = True
    user, _device, codes = recovery_account
    _verified(client, user)
    payload = {**_CONFIRM, "token": codes[0]}
    with patch("core.views.mfa.generate_backup_codes", side_effect=RuntimeError("failed to replace codes")):
        assert client.post(_REGENERATE, payload).url == "/mfa/settings/"

    assert client.post(_REGENERATE, payload).url == "/mfa/settings/"
    assert client.post(reverse("sudo_mode"), {"password": _PASSWORD, "otp_token": codes[0]}).status_code == 403
    signed_out = Client()
    recovery = signed_out.post(
        reverse("core:lockout_recovery_backup_code"), {"username": user.username, "backup_code": codes[0]}
    )
    assert recovery.status_code == 200
    signed_out.force_login(user)
    assert signed_out.post("/mfa/verify/", {"token": codes[0], "mode": "backup"}).status_code == 200
    assert not signed_out.session.get("mfa_verified")
    assert _stored(user) == {_hash_code(code) for code in codes[1:]}
    assert AuditLog.objects.filter(user=user, action=AuditLog.Action.BACKUP_CODES_USED).count() == 1


def test_last_login_proof_is_bound_to_rotated_session_and_one_use(client, recovery_account):
    user, _device, codes = recovery_account
    _login_with_last_code(client, user, codes)
    continuation_form = client.get("/mfa/settings/").content
    assert b'name="method" value="last_backup"' in continuation_form
    assert b'id="id_regen_token"' not in continuation_form
    assert b"data-open-regeneration" in continuation_form

    other_session = Client()
    _verified(other_session, user)
    assert other_session.post(_REGENERATE, _CONTINUE).url == "/mfa/settings/"
    assert not _stored(user)

    assert client.post(_REGENERATE, _CONTINUE).url == "/mfa/backup-codes/"
    new_codes = _stored(user)
    assert len(new_codes) == 10
    assert client.post(_REGENERATE, _CONTINUE).url == "/mfa/settings/"
    assert _stored(user) == new_codes
    assert other_session.get("/mfa/settings/").status_code == 200


def test_expired_proof_requires_another_factor(client, recovery_account):
    user, _device, codes = recovery_account
    _login_with_last_code(client, user, codes)
    type(user).objects.filter(pk=user.pk).update(mfa_backup_recovery_expires_at=timezone.now() - timedelta(seconds=1))

    assert client.post(_REGENERATE, _CONTINUE).url == "/mfa/settings/"
    assert b'id="id_regen_token"' in client.get("/mfa/settings/").content
    assert not _stored(user)


def test_proof_is_bound_to_account_and_regeneration_purpose(client, recovery_account, admin_user):
    user, _device, codes = recovery_account
    _login_with_last_code(client, user, codes)
    session_key = client.session.session_key
    user.refresh_from_db()
    assert has_backup_recovery_proof(user, session_key)
    admin_user.mfa_backup_recovery_digest = user.mfa_backup_recovery_digest
    admin_user.mfa_backup_recovery_expires_at = user.mfa_backup_recovery_expires_at
    assert not has_backup_recovery_proof(admin_user, session_key)

    user.mfa_backup_recovery_digest = salted_hmac(
        "core.security.mfa.unrelated_purpose",
        f"{user.pk}:{session_key}:{user.get_session_auth_hash()}",
        algorithm="sha256",
    ).hexdigest()
    assert not has_backup_recovery_proof(user, session_key)


@pytest.mark.django_db(transaction=True)
@pytest.mark.postgres
def test_concurrent_continuation_commits_only_once(client, recovery_account, settings):
    user, _device, codes = recovery_account
    _login_with_last_code(client, user, codes)
    shared_key = client.session.session_key
    barrier = Barrier(2, timeout=5)

    @contextmanager
    def synchronize_before_replacement(request, response):
        barrier.wait()
        with mfa_completion_session(request, response):
            yield

    def accept():
        close_old_connections()
        try:
            browser = Client()
            browser.cookies[settings.SESSION_COOKIE_NAME] = shared_key
            return browser.post(_REGENERATE, _CONTINUE).url
        finally:
            close_old_connections()

    with (
        patch("core.views.mfa.mfa_completion_session", synchronize_before_replacement),
        patch("core.views.mfa.send_mail") as send,
        ThreadPoolExecutor(max_workers=2) as pool,
    ):
        urls = list(pool.map(lambda _: accept(), range(2)))

    assert sorted(urls) == ["/mfa/backup-codes/", "/mfa/settings/"]
    assert len(_stored(user)) == 10
    assert AuditLog.objects.filter(user=user, action=AuditLog.Action.BACKUP_CODES_REGENERATED).count() == 1
    send.assert_called_once()


def test_no_notification_address_does_not_consume_code(client, recovery_account):
    user, _device, codes = recovery_account
    user.email = ""
    user.save(update_fields=["email"])
    _verified(client, user)

    response = client.post(_REGENERATE, {"password": _PASSWORD, "confirm_regeneration": "on", "token": codes[0]})

    assert response.url == "/mfa/settings/"
    assert _stored(user) == {_hash_code(code) for code in codes}


@pytest.mark.django_db(transaction=True)
def test_notification_failure_keeps_the_committed_successor(client, recovery_account):
    user, _device, codes = recovery_account
    _verified(client, user)
    old_key = client.session.session_key

    with patch("core.views.mfa.send_mail", side_effect=OSError("mail unavailable")):
        response = client.post(_REGENERATE, {**_CONFIRM, "token": codes[0]})

    assert response.url == "/mfa/backup-codes/"
    assert client.session.session_key != old_key
    assert client.get(response.url).status_code == 200
    assert len(_stored(user)) == 10 and _hash_code(codes[0]) not in _stored(user)


_MESSAGE_ID = "mfa-settings-message"


def _opening_tag(html, element_id):
    return re.search(rf'<input[^>]*\bid="{element_id}"[^>]*>', html, re.DOTALL).group(0)


def _panel_is_open(html):
    return "data-open-regeneration" in html


class TestTheFormAfterAnError:
    """The rejected form is open again, and the field to correct is marked; the script focuses it."""

    @pytest.mark.parametrize(
        ("rejected", "field", "other", "message"),
        [
            ({"token": "000000"}, "id_regen_token", "id_regen_password", "Der Authenticator- oder Backup-Code fehlt"),
            ({"password": "wrong"}, "id_regen_password", "id_regen_token", "Das eingegebene Passwort ist ungültig."),
        ],
        ids=["wrong code", "wrong password"],
    )
    def test_it_is_open_and_the_field_points_to_the_message(
        self, client, recovery_account, rejected, field, other, message
    ):
        user, _device, codes = recovery_account
        _verified(client, user)
        response = client.post(_REGENERATE, {**_CONFIRM, "token": codes[0], **rejected}, follow=True)

        html = response.content.decode()
        assert _panel_is_open(html)
        assert 'aria-invalid="true"' in _opening_tag(html, field)
        assert f'aria-describedby="{_MESSAGE_ID}"' in _opening_tag(html, field)
        assert html.count('aria-invalid="true"') == 1
        assert "aria-describedby" not in _opening_tag(html, other)
        assert html.count(f'id="{_MESSAGE_ID}"') == 1
        assert message in html.split(f'id="{_MESSAGE_ID}"')[1].split("</div>")[0]

        # The message appears once; the next visit starts with a closed form again.
        html = client.get("/mfa/settings/").content.decode()
        assert not _panel_is_open(html)
        assert 'aria-invalid="true"' not in html

    def test_an_expired_continuation_asks_for_a_code(self, client, recovery_account):
        user, _device, codes = recovery_account
        _login_with_last_code(client, user, codes)
        expired = timezone.now() - timedelta(seconds=1)
        type(user).objects.filter(pk=user.pk).update(mfa_backup_recovery_expires_at=expired)

        html = client.post(_REGENERATE, _CONTINUE, follow=True).content.decode()

        assert _panel_is_open(html)
        assert 'aria-invalid="true"' in _opening_tag(html, "id_regen_token")
        assert "Verwende einen aktuellen Authenticator- oder Backup-Code." in html

    def test_other_messages_leave_it_closed(self, client, recovery_account):
        user, _device, _codes = recovery_account
        _verified(client, user)

        html = client.get("/mfa/backup-codes/", follow=True).content.decode()

        assert "Backup-Codes werden nur bis zur Bestätigung angezeigt." in html
        assert not _panel_is_open(html)
        assert 'aria-invalid="true"' not in html
