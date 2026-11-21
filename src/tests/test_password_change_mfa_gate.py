"""A password-only session of an MFA account cannot change the password (Refs #3029).

``/password-change/`` is exempt from MFA enforcement so that accounts without
a second factor can complete a forced change. For an account that has a
confirmed factor, the password alone must not be enough to set a new one.
"""

import pytest
from django_otp.oath import totp as oath_totp
from django_otp.plugins.otp_totp.models import TOTPDevice

from core.models import User

pytestmark = pytest.mark.django_db

OLD = "testpass123"
NEW = "Neues!Passw0rt-3029"
VERIFY_NEXT = "/mfa/verify/?next=%2Fpassword-change%2F"


def _device(user):
    return TOTPDevice.objects.create(user=user, name="test", confirmed=True)


def _token(device):
    token = oath_totp(device.bin_key, step=device.step, t0=device.t0, digits=device.digits)
    return f"{token:0{device.digits}d}"


def _force_change(user):
    user.must_change_password = True
    user.save(update_fields=["must_change_password"])


def _post_change(client):
    return client.post("/password-change/", {"old_password": OLD, "new_password1": NEW, "new_password2": NEW})


def _password_is(user, password):
    return User.objects.get(pk=user.pk).check_password(password)


def test_password_only_session_is_sent_to_verify(client, staff_user):
    _device(staff_user)
    client.force_login(staff_user)

    response = _post_change(client)
    assert _password_is(staff_user, OLD)
    assert response.status_code == 302
    assert response.headers["Location"] == "/mfa/verify/"

    response = client.get("/password-change/")
    assert response.status_code == 302
    assert response.headers["Location"] == VERIFY_NEXT


def test_verified_session_changes_the_password(client, staff_user):
    device = _device(staff_user)
    client.force_login(staff_user)

    response = client.post(VERIFY_NEXT, {"token": _token(device)})
    assert response.headers["Location"] == "/password-change/"
    assert client.get("/password-change/").status_code == 200
    assert _post_change(client).status_code == 302
    assert _password_is(staff_user, NEW)


def test_forced_change_without_a_device_is_unchanged(client, staff_user):
    _force_change(staff_user)
    client.force_login(staff_user)

    assert client.get("/clients/").headers["Location"].startswith("/password-change/")
    assert client.get("/password-change/").status_code == 200
    assert _post_change(client).status_code == 302
    fresh = User.objects.get(pk=staff_user.pk)
    assert fresh.check_password(NEW)
    assert fresh.must_change_password is False


def test_forced_change_with_a_device_verifies_first_without_a_loop(client, staff_user):
    device = _device(staff_user)
    _force_change(staff_user)
    client.force_login(staff_user)

    assert client.get("/clients/").headers["Location"].startswith("/password-change/")
    assert client.get("/password-change/").headers["Location"] == VERIFY_NEXT
    assert client.get(VERIFY_NEXT).status_code == 200
    # The passkey ceremony and its script catalogue stay reachable as well.
    assert client.get("/webauthn/jsi18n/").status_code == 200
    begin = client.post("/webauthn/authentication/begin/")
    assert not begin.headers.get("Location", "").startswith("/password-change/")
    # Everything else of the MFA area still waits for the forced change.
    assert client.get("/mfa/settings/").headers["Location"].startswith("/password-change/")

    response = client.post(VERIFY_NEXT, {"token": _token(device)})
    assert response.headers["Location"] == "/password-change/"
    assert client.get("/password-change/").status_code == 200
    assert _post_change(client).status_code == 302
    fresh = User.objects.get(pk=staff_user.pk)
    assert fresh.check_password(NEW)
    assert fresh.must_change_password is False
