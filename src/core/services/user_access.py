"""Einrichtungsgebundene Benutzerverwaltung fuer den Zugaenge-Hub (#1871).

``core_user`` ist absichtlich keine RLS-Tabelle. Deshalb beginnen die
einrichtungsgebundenen Einstiege dieses Moduls mit einem expliziten
Facility-Filter und schliessen ``super_admin`` aus; Views greifen nie direkt
per PK auf ``User`` zu. Einzige Ausnahme ist der installationsweite
Einladungs-Resend fuer aktive, authentifizierte ``super_admin``-Actors.

The second-factor reset (Refs #2469) follows the same split:
``reset_managed_user_mfa`` is the facility-scoped entry of the access hub,
``reset_user_mfa`` the core that the user admin action calls for
``super_admin``. The core repeats the full permission check itself.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, replace

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connection, transaction
from django.shortcuts import get_object_or_404
from django.utils.translation import gettext_lazy as _
from django_otp.plugins.otp_static.models import StaticDevice

from core.models import AuditLog, Facility, User
from core.models import EncryptedTOTPDevice as TOTPDevice
from core.services.audit import audit_event
from core.services.audit.chain import lock_chains
from core.services.form_state import require_form_state, sign_form_state
from core.services.security import is_locked, send_invite_email, unlock
from core.services.security.credentials import RevocationReason, revoke_credentials
from core.services.security.login_lockout import locked_user_ids
from core.services.security.mfa import mfa_change_transaction, remove_backup_codes, revoke_mfa_sessions

logger = logging.getLogger(__name__)

_ASSIGNABLE_ROLES = frozenset(role for role in User.Role.values if role != User.Role.SUPER_ADMIN)
_EDITABLE_FIELDS = (
    "username",
    "email",
    "display_name",
    "role",
    "is_active",
    "mfa_required",
    "can_confirm_deletion",
)


_ACCESS_STATE_SALT = "core.user_access.form_state"


def user_access_basis_token(user):
    """Baseline of every editable access field, bound to account and facility."""
    return sign_form_state(user, fields=_EDITABLE_FIELDS, facility_id=user.facility_id, salt=_ACCESS_STATE_SALT)


def can_resend_invitation(user: User) -> bool:
    """The setup page refuses the link of a deactivated account, so it gets no new one (Refs #3356)."""
    return bool(user.is_active and user.email and user.must_change_password)


@dataclass(frozen=True)
class UserAccessRow:
    user: User
    is_locked: bool

    @property
    def can_resend_invite(self) -> bool:
        return can_resend_invitation(self.user)


@dataclass(frozen=True)
class UserInvitationResult:
    user: User
    sent: bool


@dataclass(frozen=True)
class MFAResetResult:
    """Rows removed by a second-factor reset (Refs #2469)."""

    totp_devices: int
    passkeys: int
    backup_codes: int
    backup_devices: int

    @property
    def removed_anything(self) -> bool:
        return bool(self.totp_devices or self.passkeys or self.backup_devices)


def _assert_actor(facility, actor) -> None:
    if (
        not getattr(actor, "is_authenticated", False)
        or not getattr(actor, "is_facility_admin", False)
        or actor.facility_id != getattr(facility, "pk", None)
    ):
        raise PermissionDenied("Benutzerverwaltung ist nur in der eigenen Einrichtung erlaubt.")


def manageable_users(facility):
    """Expliziter Scope fuer die nicht durch RLS geschuetzte User-Tabelle."""
    return User.objects.filter(facility=facility).exclude(role=User.Role.SUPER_ADMIN)


def get_manageable_user(facility, pk) -> User:
    return get_object_or_404(manageable_users(facility), pk=pk)


def _lock_manageable_user(facility, pk) -> User:
    """The account as it is now, held until the caller's transaction ends."""
    return get_object_or_404(manageable_users(facility).select_for_update(no_key=True), pk=pk)


def _locked_user_ids(users: list[User], facility) -> set[int]:
    """Decided like ``is_locked(user)`` without an IP (Refs #3316), only for accounts *facility* still manages."""
    return locked_user_ids(users, manageable_users(facility))


def account_is_locked(user: User, facility) -> bool:
    """The lock state of the detail page, decided like the one of the list (Refs #3356)."""
    return user.pk in _locked_user_ids([user], facility)


def list_user_access(facility) -> list[UserAccessRow]:
    users = list(manageable_users(facility).order_by("display_name", "username", "pk"))
    locked = _locked_user_ids(users, facility)
    return [UserAccessRow(user=user, is_locked=user.pk in locked) for user in users]


def audit_invite(user: User, actor: User, trigger: str, ip_address: str | None) -> None:
    audit_event(
        AuditLog.Action.USER_INVITE_SENT,
        user=user,
        actor=actor,
        facility=user.facility,
        target_obj=user,
        detail={
            "trigger": trigger,
            "username": user.username,
            "actor_id": actor.pk,
            "actor_username": actor.get_username(),
        },
        ip_address=ip_address,
    )


def _deliver_invitation(user: User, actor: User, trigger: str, ip_address: str | None) -> bool:
    try:
        sent = send_invite_email(user)
    except Exception:
        logger.error(
            "Einladungs-E-Mail konnte nicht versendet werden",
            extra={"user_pk": user.pk},
            exc_info=False,
        )
        return False
    if sent:
        # Only a mail that left counts as sent. If this entry cannot be written,
        # the mail is out without one, and the administration sees the error.
        audit_invite(user, actor, trigger, ip_address)
    return sent


def create_invited_user(
    *,
    facility,
    actor,
    username: str,
    email: str,
    display_name: str,
    role: str,
    mfa_required: bool,
    can_confirm_deletion: bool,
    ip_address: str | None = None,
) -> UserInvitationResult:
    _assert_actor(facility, actor)
    if role not in _ASSIGNABLE_ROLES:
        raise PermissionDenied("Die Rolle Systemadministration kann hier nicht vergeben werden.")
    if not email:
        raise ValidationError(_("Für den Einladungsversand ist eine E-Mail-Adresse erforderlich."))

    try:
        with transaction.atomic():
            user = User(
                facility=facility,
                username=username,
                email=email,
                display_name=display_name,
                role=role,
                mfa_required=mfa_required,
                can_confirm_deletion=can_confirm_deletion,
                must_change_password=True,
            )
            user.set_unusable_password()
            user._audit_actor = actor  # type: ignore[attr-defined]  # transienter Signal-Kontext
            user.save()
    except IntegrityError as exc:
        # The foreign key notices a facility deleted meanwhile only at commit. Looking
        # after that has failed needs no lock on the facility (Refs #3360).
        if connection.in_atomic_block or Facility.objects.filter(pk=facility.pk).exists():
            raise
        raise ValidationError(_("Die Einrichtung ist nicht mehr vorhanden.")) from exc

    return UserInvitationResult(
        user=user,
        sent=_deliver_invitation(user, actor, "invite_create", ip_address),
    )


def update_user_access(
    user: User, *, facility, actor, ip_address: str | None = None, basis_token: str | None = None, **values
) -> User:
    _assert_actor(facility, actor)
    if values.get("role") not in _ASSIGNABLE_ROLES:
        raise PermissionDenied("Die Rolle Systemadministration kann hier nicht vergeben werden.")

    with transaction.atomic():
        target = _lock_manageable_user(facility, user.pk)
        if target.pk == actor.pk and (values.get("role") != User.Role.FACILITY_ADMIN or not values.get("is_active")):
            raise PermissionDenied("Der eigene Administrationszugang darf nicht entzogen werden.")

        require_form_state(
            basis_token, target, fields=_EDITABLE_FIELDS, facility_id=facility.pk, salt=_ACCESS_STATE_SALT
        )
        old_is_active = target.is_active
        changed_fields = []
        for name in _EDITABLE_FIELDS:
            value = values[name]
            if getattr(target, name) != value:
                setattr(target, name, value)
                changed_fields.append(name)
        if not changed_fields:
            return target

        # Account, chain, then the UPDATE: a new sign-in name makes it take the
        # key lock, which an audit entry naming the account waits for at commit
        # while it holds its chain lock. Every entry of this change goes to the
        # chain of *facility* (Refs #3359).
        lock_chains([facility.pk])
        target._audit_actor = actor  # type: ignore[attr-defined]  # transienter Signal-Kontext
        target.save(update_fields=changed_fields)

        # Rolle, Deaktivierung und Loeschbestaetigungsrecht besitzen bereits
        # eigene Signal-Actions. USER_ACCESS_UPDATED schliesst nur die Luecken
        # (MFA-Pflicht, Login-/Anzeige-/Mail-Kennung und Reaktivierung).
        uncovered = set(changed_fields) - {"role", "can_confirm_deletion"}
        if "is_active" in uncovered and old_is_active and not target.is_active:
            uncovered.remove("is_active")
        if uncovered:
            audit_event(
                AuditLog.Action.USER_ACCESS_UPDATED,
                user=target,
                actor=actor,
                facility=facility,
                target_obj=target,
                detail={
                    "changed_fields": sorted(uncovered),
                    "username": target.username,
                    "actor_id": actor.pk,
                    "actor_username": actor.get_username(),
                },
                ip_address=ip_address,
            )
        return target


def _renew_invitation(user: User, accounts, *, actor, ip_address: str | None) -> bool:
    """Send a new setup link to *user* while the account is among *accounts*, active and not set up yet.

    Right, setup state and the revocation of an initial password are decided
    and written under one row lock, together with the entry of the revocation
    (Refs #3356). The mail follows after the commit: a slow mail server must
    not hold the account and the audit chain of the facility.

    Returns whether a mail left; a deactivated account gets none.
    """
    with transaction.atomic():
        target = get_object_or_404(accounts.select_for_update(no_key=True), pk=user.pk)
        # The caller names the address the link goes to.
        user.email = target.email
        if not target.email or not target.must_change_password:
            raise ValidationError(
                _("Ein Setup-Link kann nur für einen noch nicht eingerichteten Zugang versendet werden.")
            )
        if not can_resend_invitation(target):
            return False
        # Der E-Mail-lose Legacy-Fallback kann nach dem Nachtragen einer Adresse
        # noch ein nutzbares Initialpasswort tragen. Vor dem neuen Setup-Link wird
        # es samt Offline-/Session-Zugang explizit entwertet.
        if target.has_usable_password():
            target.set_unusable_password()
            target.save(update_fields=["password"])
            revoke_credentials(target, reason=RevocationReason.PRIVILEGE_REVOKED)
            audit_event(
                AuditLog.Action.CREDENTIALS_REVOKED,
                user=target,
                actor=actor,
                facility=target.audit_facility,
                target_obj=target,
                detail={
                    "reason": "invite_resend",
                    "username": target.username,
                    "actor_id": actor.pk,
                    "actor_username": actor.get_username(),
                },
                ip_address=ip_address,
            )
    return _deliver_invitation(target, actor, "invite_resend", ip_address)


def resend_user_invitation(user: User, *, facility, actor, ip_address: str | None = None) -> bool:
    _assert_actor(facility, actor)
    return _renew_invitation(user, manageable_users(facility), actor=actor, ip_address=ip_address)


def resend_invitation_for_any_user(target: User, *, actor, ip_address: str | None = None) -> bool:
    """Einladung installationsweit durch die Systemadministration erneut senden."""
    if (
        not getattr(actor, "is_authenticated", False)
        or not getattr(actor, "is_active", False)
        or not getattr(actor, "is_super_admin", False)
    ):
        raise PermissionDenied("Der installationsweite Einladungsversand ist nur für super_admin erlaubt.")
    return _renew_invitation(target, User.objects.all(), actor=actor, ip_address=ip_address)


def unlock_managed_user(user: User, *, facility, actor, ip_address: str | None = None) -> bool:
    _assert_actor(facility, actor)
    # Decided and written under the row lock: an account that was promoted or
    # moved meanwhile answers like an unknown one (Refs #3356).
    with transaction.atomic():
        target = _lock_manageable_user(facility, user.pk)
        if not is_locked(target):
            return False
        unlock(target, unlocked_by=actor, ip_address=ip_address)
    return True


def _webauthn_credentials():
    # Imported lazily like in ``core.views.mfa``: the third-party model is only
    # needed on this path.
    from django_otp_webauthn.models import WebAuthnCredential

    return WebAuthnCredential.objects


def has_second_factor(user: User) -> bool:
    """True if the account holds any second-factor row a reset would remove.

    Counts unconfirmed TOTP devices and a backup-code device as well: the reset
    removes them, so the action must stay reachable while one is left.
    """
    return (
        TOTPDevice.objects.filter(user=user).exists()
        or _webauthn_credentials().filter(user=user).exists()
        or StaticDevice.objects.filter(user=user).exists()
    )


def _assert_can_reset_mfa(target: User, actor) -> None:
    """Who may reset whose second factor (Refs #2469).

    Mirrors the account-management rules: ``super_admin`` reaches every
    account, ``facility_admin`` only accounts of the own facility and never a
    ``super_admin`` account (``manageable_users``). Nobody resets the own
    account here -- that is ``MFADisableView`` with its own rules.
    """
    if not getattr(actor, "is_authenticated", False) or not getattr(actor, "is_active", False):
        raise PermissionDenied("Second-factor reset requires an active, signed-in administrator.")
    if actor.pk == target.pk:
        raise PermissionDenied("The own second factor cannot be reset through account management.")
    if getattr(actor, "is_super_admin", False):
        return
    if (
        getattr(actor, "is_facility_admin", False)
        and actor.facility_id is not None
        and target.facility_id == actor.facility_id
        and not target.is_super_admin
    ):
        return
    raise PermissionDenied("Second-factor reset is not allowed for this account.")


def reset_user_mfa(target: User, *, actor, ip_address: str | None = None) -> MFAResetResult:
    """Remove every TOTP device, passkey and backup code of ``target`` (Refs #2469).

    Recovery path for a person who lost the authenticator and used up the
    backup codes. Afterwards the existing enforcement switch
    (``MFAEnforcementMiddleware``) sends the next sign-in of an account with
    mandatory 2FA to ``/mfa/setup/``.

    The target row is locked for the removal so that two parallel resets
    produce one audit row: the second one finds nothing left and writes
    nothing. The audit row (``MFA_RESET_BY_ADMIN``) carries target, actor and
    the target's facility; the detail holds counters only, never key material.

    Every session of the target ends as well: a session that already passed
    the second factor would otherwise keep running, possibly on the very
    device that got lost. ``User.revoke_sessions`` changes the stored password
    hash in the same transaction, so Django signs each of them out at its
    next request -- independent of the bounded session scan of
    ``flush_user_sessions``. If that cannot be stored
    (``SessionRevocationError``), nothing is removed and nothing is audited;
    a failed audit write likewise rolls the revocation back.
    """
    _assert_can_reset_mfa(target, actor)

    # The facility-bound lock also rejects an account moved since authorization.
    with mfa_change_transaction(target) as locked:
        _assert_can_reset_mfa(locked, actor)
        totp_devices = TOTPDevice.objects.filter(user=locked)
        passkeys = _webauthn_credentials().filter(user=locked)
        result = MFAResetResult(
            totp_devices=totp_devices.count(),
            passkeys=passkeys.count(),
            backup_codes=0,
            backup_devices=StaticDevice.objects.filter(user=locked).count(),
        )
        if not result.removed_anything:
            return result
        revoke_mfa_sessions(locked)
        totp_devices.delete()
        passkeys.delete()
        # Counted while they are removed: a code can be used until then (Refs #3365).
        result = replace(result, backup_codes=remove_backup_codes(locked))
        audit_event(
            AuditLog.Action.MFA_RESET_BY_ADMIN,
            user=locked,
            actor=actor,
            facility=locked.audit_facility,
            target_obj=locked,
            detail={
                "username": locked.username,
                "actor_id": actor.pk,
                "actor_username": actor.get_username(),
                "totp_devices_removed": result.totp_devices,
                "passkeys_removed": result.passkeys,
                "backup_codes_removed": result.backup_codes,
            },
            ip_address=ip_address,
        )

    return result


def reset_managed_user_mfa(user: User, *, facility, actor, ip_address: str | None = None) -> MFAResetResult:
    """Facility-scoped entry of the access hub (Refs #2469)."""
    _assert_actor(facility, actor)
    target = get_manageable_user(facility, user.pk)
    return reset_user_mfa(target, actor=actor, ip_address=ip_address)
