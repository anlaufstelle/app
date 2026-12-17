"""Per-account cooldown for password-reset and unlock mails (Refs #3232).

Both requests answer every caller alike and are limited per source IP only,
so one address could otherwise receive a mail on every request. Each account
and flow gets at most one mail per cooldown instead. The cooldown

- lives in the shared cache (Redis or the database cache in production), so
  it holds across worker processes;
- starts only once a mail was handed to the mail backend; a failed delivery
  releases it again;
- is bound to the state that keeps the mailed link valid. When that state
  changes (password, last login or address for the reset link, a later
  unlock for the unlock link), the earlier link no longer works and a new
  mail may go out at once;
- runs separately for unlock links that are already spent when mailed. An
  unlock link anchors on the latest failed login; without one since the last
  unlock it never works. Such a mail starts its own cooldown and never holds
  back a working link, so once the account has failed logins again a working
  link goes out at once and only that one starts the cooldown for working
  links. New failed logins do not spend it. At most two unlock mails per
  account, cooldown and latest unlock follow;
- never lasts longer than the link it protects.

So whenever a request is held back while the account needs the link, the
mailbox holds a working one, and nobody can hold back the recovery of an
account.

Suppressed requests leave one audit row per account, flow and cooldown; the
caller sees no difference.
"""

from __future__ import annotations

import hashlib
from uuid import uuid4

from django.conf import settings
from django.core.cache import cache
from django.utils.crypto import salted_hmac

from core.models import AuditLog
from core.services.security.lockout_recovery import _MAX_AGE_SECONDS

RESET_FLOW = "password_reset"
UNLOCK_FLOW = "lockout_recovery"

#: ``reason`` of the audit row for the first suppressed request in a cooldown.
COOLDOWN_REASON = "mail_cooldown"


def unlock_mail_anchor(user) -> str:
    """Match the link check: an unlock in any chain ends this account's cooldown."""
    from core.services.system import rls_bypass_for_read

    with rls_bypass_for_read():
        latest_unlock = (
            AuditLog.objects.filter(user=user, action=AuditLog.Action.LOGIN_UNLOCK)
            .order_by("-timestamp", "-id")
            .values_list("id", flat=True)
            .first()
        )
    return str(latest_unlock or "")


def _link_lifetime(flow: str) -> int:
    return settings.PASSWORD_RESET_TIMEOUT if flow == RESET_FLOW else _MAX_AGE_SECONDS


def _digest(flow: str, user, link_works: bool, anchor: str | None) -> str:
    if flow == RESET_FLOW:
        # The inputs of Django's reset token besides its timestamp; keyed, so
        # the cache key reveals nothing about the password hash.
        value = f"{user.password}|{user.last_login}|{user.email}"
        state = salted_hmac("core.recovery_mail.password_reset", value, algorithm="sha256").hexdigest()
    else:
        if anchor is None:
            anchor = unlock_mail_anchor(user)
        state = f"{anchor}:{'works' if link_works else 'spent'}"
    subject = f"{flow}:{user.pk}:{state}"
    return hashlib.sha256(subject.encode()).hexdigest()


def _timeout(flow: str) -> int:
    return min(settings.RECOVERY_MAIL_COOLDOWN_SECONDS, _link_lifetime(flow))


def claim_mail(flow: str, user, *, link_works: bool = True, anchor: str | None = None) -> bool:
    """Start the cooldown and return True, or False while one runs.

    ``link_works`` tells whether the link to be mailed works right now; a
    fresh reset link always does.
    """
    digest = _digest(flow, user, link_works, anchor)
    return cache.add(f"recovery-mail-sent:{digest}", uuid4().hex, timeout=_timeout(flow))


def release_mail(flow: str, user, *, link_works: bool = True, anchor: str | None = None) -> None:
    """End the cooldown after a failed delivery."""
    digest = _digest(flow, user, link_works, anchor)
    cache.delete(f"recovery-mail-sent:{digest}")


def first_suppression(flow: str, user, *, link_works: bool = True, anchor: str | None = None) -> bool | None:
    """True for the first repeat, False for a later one, None if the window closed."""
    digest = _digest(flow, user, link_works, anchor)
    window = cache.get(f"recovery-mail-sent:{digest}")
    if window is None:
        return None
    # A late repeat can outlive the original cooldown. Respect older workers' boolean markers.
    suffix = "" if window is True else f":{window}"
    return cache.add(f"recovery-mail-suppressed:{digest}{suffix}", True, timeout=_timeout(flow))


def mail_decision(flow: str, user, *, link_works: bool = True, anchor: str | None = None) -> tuple[bool, bool]:
    """Return whether to send and whether to audit a suppressed request."""
    for _ in range(2):
        if claim_mail(flow, user, link_works=link_works, anchor=anchor):
            return True, False
        first = first_suppression(flow, user, link_works=link_works, anchor=anchor)
        if first is not None:
            return False, first
        # Expiry or a failed delivery released the reservation. Try once more.
    # Both claims were denied. Record the suppression without sending unreserved mail.
    return False, True
