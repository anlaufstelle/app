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

from django.conf import settings
from django.core.cache import cache
from django.utils.crypto import salted_hmac

from core.models import AuditLog
from core.services.security.lockout_recovery import _MAX_AGE_SECONDS

RESET_FLOW = "password_reset"
UNLOCK_FLOW = "lockout_recovery"

#: ``reason`` of the audit row for the first suppressed request in a cooldown.
COOLDOWN_REASON = "mail_cooldown"


def _link_state(flow: str, user, link_works: bool) -> str:
    if flow == RESET_FLOW:
        # The inputs of Django's reset token besides its timestamp; keyed, so
        # the cache key reveals nothing about the password hash.
        value = f"{user.password}|{user.last_login}|{user.email}"
        return salted_hmac("core.recovery_mail.password_reset", value, algorithm="sha256").hexdigest()
    # An unlock link is spent once a later unlock exists (verify_recovery_token).
    latest_unlock = (
        AuditLog.objects.filter(user=user, action=AuditLog.Action.LOGIN_UNLOCK)
        .order_by("-timestamp", "-id")
        .values_list("id", flat=True)
        .first()
    )
    return f"{latest_unlock or ''}:{'works' if link_works else 'spent'}"


def _link_lifetime(flow: str) -> int:
    return settings.PASSWORD_RESET_TIMEOUT if flow == RESET_FLOW else _MAX_AGE_SECONDS


def _key(kind: str, flow: str, user, link_works: bool) -> str:
    subject = f"{flow}:{user.pk}:{_link_state(flow, user, link_works)}"
    return f"recovery-mail-{kind}:" + hashlib.sha256(subject.encode()).hexdigest()


def _timeout(flow: str) -> int:
    return min(settings.RECOVERY_MAIL_COOLDOWN_SECONDS, _link_lifetime(flow))


def claim_mail(flow: str, user, *, link_works: bool = True) -> bool:
    """Start the cooldown and return True, or False while one runs.

    ``link_works`` tells whether the link to be mailed works right now; a
    fresh reset link always does.
    """
    return cache.add(_key("sent", flow, user, link_works), True, timeout=_timeout(flow))


def release_mail(flow: str, user, *, link_works: bool = True) -> None:
    """End the cooldown after a failed delivery."""
    cache.delete(_key("sent", flow, user, link_works))


def first_suppression(flow: str, user, *, link_works: bool = True) -> bool:
    """True for the first suppressed request of a cooldown, so it gets audited."""
    return cache.add(_key("suppressed", flow, user, link_works), True, timeout=_timeout(flow))
