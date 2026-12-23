"""Single-use, server-keyed backup codes and second-factor verification."""

from __future__ import annotations

import base64
import hmac
import re
import secrets
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta

from django.core.exceptions import PermissionDenied, ValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac
from django_otp.plugins.otp_static.models import StaticDevice, StaticToken

# TOTP access uses the proxy model with an encrypted secret (ADR-031).
from core.models import AuditLog, User
from core.models import EncryptedTOTPDevice as TOTPDevice
from core.models.user import SessionRevocationError
from core.services.audit import audit_event

BACKUP_CODES_COUNT = 10
BACKUP_DEVICE_NAME = "backup"
# The 128-bit input has 22 URL-safe characters; legacy 32-bit codes are rejected.
_CODE_BYTES = 16
_BACKUP_CODE_FORM = re.compile(r"[A-Za-z0-9_-]{22}")
_BACKUP_RECOVERY_WINDOW = timedelta(minutes=5)


def _generate_code() -> str:
    """Return a 128-bit backup code as an unpadded base64url string."""
    return secrets.token_urlsafe(_CODE_BYTES)


def _hash_code(code: str) -> str:
    """Return a purpose-separated, 96-bit HMAC fitting StaticToken's field.

    The key derives from SECRET_KEY. Changing it invalidates issued codes;
    a database digest alone is neither a credential nor an offline guessing oracle.
    """
    key = salted_hmac("core.security.backup_codes", "storage", algorithm="sha256").digest()
    return base64.urlsafe_b64encode(hmac.digest(key, code.encode("utf-8"), "sha256")).decode("ascii")[:16]


def _get_or_create_device(user) -> StaticDevice:
    device, _created = StaticDevice.objects.select_for_update().get_or_create(
        user=user,
        name=BACKUP_DEVICE_NAME,
        defaults={"confirmed": True},
    )
    # Legacy-Datensätze könnten unconfirmed sein — in dem Fall reparieren,
    # damit verify_token() den Device überhaupt als gültig zählt.
    if not device.confirmed:
        device.confirmed = True
        device.save(update_fields=["confirmed"])
    return device


def draw_backup_codes() -> list[str]:
    """Return a new set of codes in clear text without making it valid for anyone."""
    return [_generate_code() for _ in range(BACKUP_CODES_COUNT)]


@transaction.atomic
def store_backup_codes(user, codes: list[str]) -> None:
    """Make ``codes`` the only valid backup codes of the account; store their digests."""
    # Serialize account/device creation and lock the device before its tokens.
    # The same lock as ``mfa_change_transaction``, which may hold the account
    # already: a stronger one would turn it back into the lock an audit entry
    # naming the account waits for at commit (Refs #3359).
    locked = User.objects.select_for_update(no_key=True).get(pk=user.pk)
    device = _get_or_create_device(locked)
    device.token_set.all().delete()
    StaticToken.objects.bulk_create([StaticToken(device=device, token=_hash_code(code)) for code in codes])
    if locked.mfa_backup_recovery_digest:
        User.objects.filter(pk=locked.pk).update(mfa_backup_recovery_digest="", mfa_backup_recovery_expires_at=None)


def generate_backup_codes(user) -> list[str]:
    """Generate a fresh set of backup codes for a user.

    Replaces any previously issued codes. Returns the codes in clear text —
    the caller must display them exactly once and not persist them anywhere
    else. Only server-keyed digests are stored in the database.
    """
    codes = draw_backup_codes()
    store_backup_codes(user, codes)
    return codes


def remove_backup_codes(locked: User) -> int:
    """Remove the codes of a locked account; return how many were still unused."""
    # Lock the device before its tokens: a code that is being used right now is
    # either gone and not counted, or it finds no device any more.
    devices = StaticDevice.objects.select_for_update().filter(user=locked)
    device_pks = [device.pk for device in devices]
    removed, _info = StaticToken.objects.filter(device__in=device_pks).delete()
    StaticDevice.objects.filter(user=locked, pk__in=device_pks).delete()
    return removed


def remaining_backup_codes(user) -> int:
    """Number of unused backup codes for the given user (0 if none)."""
    device = StaticDevice.objects.filter(user=user, name=BACKUP_DEVICE_NAME).first()
    if device is None:
        return 0
    return device.token_set.count()


@transaction.atomic
def verify_backup_code(
    user,
    token: str,
    *,
    require_confirmed_factor: bool,
    throttle_failures: bool = True,
    on_used: Callable[[], object] | None = None,
) -> bool:
    """Consume one valid-format code atomically, returning whether it matched.

    Anonymous recovery uses endpoint limits instead of increasing the victim's
    device throttle. Authenticated verification keeps the device throttle.

    ``require_confirmed_factor`` rejects every code of an account without a
    confirmed second factor, such as after an unfinished first setup (Refs
    #3365). Only a caller that has checked the factor itself may pass ``False``.

    ``on_used`` runs in the same transaction once the code is used up: if it
    raises, the code stays valid. Nothing runs for a refused code.
    """
    if not token:
        return False
    # The codes before the chain lock that ``on_used`` may take, as in every change
    # of a factor and in the deletion of the account (Refs #3365).
    device = StaticDevice.objects.select_for_update().filter(user=user, name=BACKUP_DEVICE_NAME, confirmed=True).first()
    if device is None:
        return False
    # Throttle-Pruefung wie in StaticDevice.verify_token.
    verify_allowed, _ = device.verify_is_allowed()
    if not verify_allowed:
        return False

    # Atomarer Consume (Refs #2110): Der DELETE selbst entscheidet, welcher
    # parallele Aufruf gewinnt. ``generate_backup_codes`` ersetzt das Set
    # vollstaendig und ein Satz enthaelt jeden Code nur einmal; der Filter
    # trifft also hoechstens eine Zeile.
    deleted = 0
    # Read under the device lock, which removing the last factor takes too.
    usable = not require_confirmed_factor or user.has_confirmed_mfa_device
    if _has_backup_code_form(token):
        matching = device.token_set.filter(token=_hash_code(token))
        if usable:
            deleted, _ = matching.delete()
        else:
            # One lookup as for any other code, whether or not it is stored.
            matching.exists()
    if deleted == 0:
        if throttle_failures:
            device.throttle_increment()
        return False

    device.throttle_reset(commit=False)
    device.set_last_used_timestamp(commit=False)
    # Refs #2355: persist only the fields changed by the two helpers.
    device.save(update_fields=["throttling_failure_timestamp", "throttling_failure_count", "last_used_at"])
    if on_used is not None:
        on_used()
    return True


def current_totp_device(user) -> TOTPDevice | None:
    """The account's TOTP device that every check point verifies: the oldest confirmed one.

    Refs #2328: sign-in, sudo (and with it the admin area) and backup-code
    regeneration all call this helper. Up to v0.99.1 they took ``.first()`` on
    an unordered queryset, i.e. the lowest primary key; accounts that ended up
    with several confirmed devices have been signing in with that device ever
    since, so it stays the one that counts -- an update must not lock them
    out. A factor change does not depend on this order: its confirmation step
    checks the code against the new, still unconfirmed device, and the
    acknowledgement of the new backup codes (``MFABackupCodesView.post``)
    confirms it and removes every other confirmed TOTP device in the same
    transaction. After a completed change the account has exactly one.

    Exactly ONE device, not all of them: django-otp advises against checking
    every device (``match_token``), because each failure then throttles every
    device -- using one device would gradually lock the other.
    """
    return TOTPDevice.objects.filter(user=user, confirmed=True).order_by("pk").first()


def _has_totp_form(token: str, device: TOTPDevice) -> bool:
    """Genau so viele ASCII-Ziffern, wie das Geraet Stellen hat."""
    return len(token) == device.digits and token.isascii() and token.isdigit()


def _has_backup_code_form(token: str) -> bool:
    return _BACKUP_CODE_FORM.fullmatch(token) is not None


def verify_totp_or_backup(user, token: str, *, on_backup_used=None) -> bool:
    """Verifiziert einen frischen TOTP-Token ODER Backup-Code (A3.2, Refs #1024).

    Genutzt vom Sudo-Mode-Re-Auth, wenn der User 2FA aktiv hat — ein über eine
    gestohlene Session erbeutetes Passwort allein soll sensible Aktionen nicht
    freischalten.

    Refs #2328: Die Form der Eingabe waehlt den EINEN Pruefweg, bevor ein Geraet
    beruehrt wird. Ein TOTP-Code geht nur an das geltende ``TOTPDevice``
    (``current_totp_device``; ``verify_token`` ist single-use je Zeitfenster +
    gedrosselt), ein Backup-Code nur an ``verify_backup_code`` (eigene Drossel).
    Frueher ging jede Eingabe zuerst an das TOTP-Geraet: jeder Backup-Code
    zaehlte dort als Fehlversuch, und wer Sudo mit Backup-Codes bestaetigte,
    sperrte sich schrittweise den naechsten gueltigen TOTP-Code. Eine Eingabe
    ohne eine der beiden Formen kann kein Weg annehmen; sie wird abgewiesen,
    ohne ein Geraet zu beruehren.
    """
    token = (token or "").strip().replace(" ", "")
    if not token:
        return False
    if _has_backup_code_form(token):
        # Both callers ask for a code only next to a confirmed authenticator.
        if not verify_backup_code(user, token, require_confirmed_factor=False):
            return False
        if on_backup_used is not None:
            on_backup_used()
        return True
    device = current_totp_device(user)
    if device is not None and _has_totp_form(token, device):
        return device.verify_token(token)
    return False


@contextmanager
def mfa_change_transaction(user: User, *, require_current_session: bool = False):
    """Lock the authorized account through factor changes and their audit write.

    ``FOR NO KEY UPDATE`` excludes every other change of the account, but not
    the key share lock that an audit entry naming the account needs at commit
    while it holds its chain lock (Refs #3359).
    """
    with transaction.atomic():
        locked = User.objects.select_for_update(no_key=True).filter(facility=user.facility_id, pk=user.pk).first()
        if locked is None:
            # Preserve the administrative reset's denial contract (Refs #2640).
            operation = "change" if require_current_session else "reset"
            raise PermissionDenied(f"Second-factor {operation} is not allowed for this account.")
        if require_current_session and (not locked.is_active or locked.password != user.password):
            raise PermissionDenied("The account authentication changed during the second-factor operation.")
        yield locked


def backup_notification_address(user: User) -> str | None:
    address = user.email.strip()
    try:
        validate_email(address)
    except ValidationError:
        return None
    return address


def _backup_recovery_digest(user: User, session_key: str) -> str:
    return salted_hmac(
        "core.security.mfa.backup_regeneration",
        f"{user.pk}:{session_key}:{user.get_session_auth_hash()}",
        algorithm="sha256",
    ).hexdigest()


def issue_backup_recovery_proof(locked: User, session_key: str) -> None:
    """Bind the continuation to the session rotated after the last-code login."""
    User.objects.filter(pk=locked.pk).update(
        mfa_backup_recovery_digest=_backup_recovery_digest(locked, session_key),
        mfa_backup_recovery_expires_at=timezone.now() + _BACKUP_RECOVERY_WINDOW,
    )


def has_backup_recovery_proof(user: User, session_key: str | None) -> bool:
    expiry = user.mfa_backup_recovery_expires_at
    return bool(
        session_key
        and expiry
        and expiry > timezone.now()
        and constant_time_compare(user.mfa_backup_recovery_digest, _backup_recovery_digest(user, session_key))
    )


def revoke_mfa_sessions(locked: User) -> None:
    """Persist a fresh session nonce inside ``mfa_change_transaction``.

    The row lock serializes changes against other factor changes and password
    writes. A signal-free update preserves the offline salt. Device changes
    and auditing must share the caller's transaction, so any failure restores
    the old factor and auth hash. No bounded session scan is involved.
    """
    locked.revoke_sessions()
    if User.objects.filter(facility=locked.facility_id, pk=locked.pk).update(password=locked.password) != 1:
        raise SessionRevocationError("The revoked password hash of the target was not stored.")


@dataclass(frozen=True)
class MFASetupResult:
    user: User
    device: TOTPDevice
    sessions_revoked: bool


def confirm_totp_setup(
    user: User, device_pk, *, backup_codes: list[str] | None = None, ip_address: str | None = None
) -> MFASetupResult | None:
    """Confirm only the authorized device, atomically replacing the old factor.

    ``backup_codes`` is the acknowledged set of a device change. It replaces
    the previous set in the same transaction, so that device and codes change
    together or not at all (Refs #3365). ``None`` keeps the stored codes: a
    first setup stores its set with the first valid code.
    """
    with mfa_change_transaction(user, require_current_session=True) as locked:
        device = TOTPDevice.objects.filter(user=locked, pk=device_pk, confirmed=False).first()
        if device is None:
            return None
        sessions_revoked = locked.has_confirmed_mfa_device
        if sessions_revoked:
            revoke_mfa_sessions(locked)
        device.confirmed = True
        device.save(update_fields=["confirmed"])
        replaced, _info = TOTPDevice.objects.filter(user=locked, confirmed=True).exclude(pk=device.pk).delete()
        if backup_codes is not None:
            store_backup_codes(locked, backup_codes)
            # Audit entries come last: they take the chain lock.
            audit_event(
                AuditLog.Action.BACKUP_CODES_GENERATED,
                user=locked,
                facility=locked.audit_facility,
                target_obj=locked,
                detail={"count": len(backup_codes)},
                ip_address=ip_address,
            )
        audit_event(
            AuditLog.Action.MFA_ENABLED,
            user=locked,
            facility=locked.audit_facility,
            target_obj=locked,
            detail={"event": "mfa_setup_confirmed", "count": replaced, "sessions_revoked": sessions_revoked},
            ip_address=ip_address,
        )
    return MFASetupResult(user=locked, device=device, sessions_revoked=sessions_revoked)


def disable_mfa(user: User, *, ip_address: str | None = None) -> User | None:
    """Remove every factor and its backup codes together with session revocation and audit.

    A backup code unlocks the account without a sign-in, so it must not
    outlive the last factor (Refs #3365).
    """
    from django_otp_webauthn.models import WebAuthnCredential

    with mfa_change_transaction(user, require_current_session=True) as locked:
        # Recheck enforcement under the lock, including a concurrent account change.
        if locked.is_mfa_enforced:
            raise PermissionDenied("Two-factor authentication is mandatory for this account.")
        devices = TOTPDevice.objects.filter(user=locked)
        passkeys = WebAuthnCredential.objects.filter(user=locked)
        if not devices.exists() and not passkeys.exists():
            return None
        revoke_mfa_sessions(locked)
        devices.delete()
        passkeys_deleted, _info = passkeys.delete()
        backup_codes_removed = remove_backup_codes(locked)
        audit_event(
            AuditLog.Action.MFA_DISABLED,
            user=locked,
            facility=locked.audit_facility,
            target_obj=locked,
            detail={
                "event": "mfa_disabled",
                "passkeys_removed": passkeys_deleted,
                "backup_codes_removed": backup_codes_removed,
                "sessions_revoked": True,
            },
            ip_address=ip_address,
        )
    return locked


def remove_passkey(user: User, credential_pk: int, *, ip_address: str | None = None) -> User:
    """Remove an owned passkey together with session revocation and audit."""
    from django_otp_webauthn.models import WebAuthnCredential

    with mfa_change_transaction(user, require_current_session=True) as locked:
        credentials = WebAuthnCredential.objects.filter(user=locked)
        credential = credentials.filter(pk=credential_pk).first()
        if credential is None:
            raise WebAuthnCredential.DoesNotExist("The passkey does not belong to this account.")
        if (
            credential.confirmed
            and not TOTPDevice.objects.filter(user=locked, confirmed=True).exists()
            and not credentials.filter(confirmed=True).exclude(pk=credential.pk).exists()
        ):
            raise PermissionDenied("The account's last second factor cannot be removed.")
        revoke_mfa_sessions(locked)
        credential.delete()
        audit_event(
            AuditLog.Action.WEBAUTHN_REMOVED,
            user=locked,
            facility=locked.audit_facility,
            target_obj=locked,
            detail={"event": "webauthn_removed", "credential_pk": credential_pk, "sessions_revoked": True},
            ip_address=ip_address,
        )
    return locked
