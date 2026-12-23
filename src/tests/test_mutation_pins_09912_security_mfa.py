"""Pins for MFA state cleanup, recovery-proof boundaries and audit evidence.

Source: surviving variants of the release-0.99.12 checkpoint in
``core.services.security.mfa`` (Refs #3100).
"""

from datetime import timedelta

import pytest
from django.utils import timezone
from django.utils.crypto import salted_hmac
from django_otp_webauthn.models import WebAuthnCredential

from core.models import AuditLog, User
from core.models.user import SessionRevocationError
from core.services.security import mfa
from core.services.security.mfa import (
    disable_mfa,
    generate_backup_codes,
    has_backup_recovery_proof,
    revoke_mfa_sessions,
)

pytestmark = pytest.mark.django_db

SESSION_KEY = "rotated-session-key"
# Stable purpose of issued continuation proofs; changing it invalidates proofs
# that were issued before a deployment within their validity window.
RECOVERY_PURPOSE = "core.security.mfa.backup_regeneration"


def _reference_digest(user, session_key=SESSION_KEY):
    return salted_hmac(
        RECOVERY_PURPOSE,
        f"{user.pk}:{session_key}:{user.get_session_auth_hash()}",
        algorithm="sha256",
    ).hexdigest()


def test_proof_uses_the_documented_regeneration_purpose(staff_user):
    """x__backup_recovery_digest__mutmut_1, _7, _8."""
    staff_user.mfa_backup_recovery_digest = _reference_digest(staff_user)
    staff_user.mfa_backup_recovery_expires_at = timezone.now() + timedelta(minutes=5)

    assert has_backup_recovery_proof(staff_user, SESSION_KEY)
    assert not has_backup_recovery_proof(staff_user, "another-session-key")


def test_proof_is_rejected_exactly_at_its_expiry(staff_user, monkeypatch):
    """x_has_backup_recovery_proof__mutmut_6."""
    frozen = timezone.now()
    monkeypatch.setattr(mfa.timezone, "now", lambda: frozen)
    staff_user.mfa_backup_recovery_digest = _reference_digest(staff_user)

    staff_user.mfa_backup_recovery_expires_at = frozen + timedelta(microseconds=1)
    assert has_backup_recovery_proof(staff_user, SESSION_KEY)

    staff_user.mfa_backup_recovery_expires_at = frozen
    assert not has_backup_recovery_proof(staff_user, SESSION_KEY)


def test_new_backup_codes_clear_the_whole_recovery_proof(staff_user):
    """x_generate_backup_codes__mutmut_14, _15, _17."""
    User.objects.filter(pk=staff_user.pk).update(
        mfa_backup_recovery_digest=_reference_digest(staff_user),
        mfa_backup_recovery_expires_at=timezone.now() + timedelta(minutes=5),
    )
    staff_user.refresh_from_db()

    assert len(generate_backup_codes(staff_user)) == 10

    stored = User.objects.values("mfa_backup_recovery_digest", "mfa_backup_recovery_expires_at").get(pk=staff_user.pk)
    assert stored == {"mfa_backup_recovery_digest": "", "mfa_backup_recovery_expires_at": None}


def test_disable_audit_names_the_stable_event(staff_user):
    """x_disable_mfa__mutmut_33, _34."""
    WebAuthnCredential.objects.create(
        user=staff_user,
        name="Security key",
        confirmed=True,
        credential_id=b"historic-key",
        public_key=b"public-key",
        aaguid="00000000-0000-0000-0000-000000000000",
        sign_count=0,
    )

    assert disable_mfa(staff_user) is not None

    audit = AuditLog.objects.get(user=staff_user, action=AuditLog.Action.MFA_DISABLED)
    assert audit.detail == {
        "event": "mfa_disabled",
        "passkeys_removed": 1,
        "backup_codes_removed": 0,
        "sessions_revoked": True,
    }


def test_session_revocation_write_is_bound_to_the_account_facility(staff_user, other_facility):
    """x_revoke_mfa_sessions__mutmut_4."""
    stored_password = staff_user.password
    stale = User.objects.get(pk=staff_user.pk)
    stale.facility_id = other_facility.pk

    with pytest.raises(SessionRevocationError):
        revoke_mfa_sessions(stale)

    staff_user.refresh_from_db()
    assert staff_user.password == stored_password
    assert staff_user.facility_id != other_facility.pk
