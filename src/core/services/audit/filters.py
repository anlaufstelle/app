"""Audit-log specific filter helpers.

Refs #2029
"""

from datetime import date, datetime, time, timedelta

from django.db.models import Q
from django.utils.timezone import make_aware

from core.models import AuditLog

SYSTEM_CRITICAL_ACTIONS = (
    AuditLog.Action.LOGIN_FAILED,
    AuditLog.Action.SECURITY_VIOLATION,
    AuditLog.Action.DELETE,
    AuditLog.Action.DELETION_APPROVED,
)

# ``reason`` of the ``LOGIN_FAILED`` entry for the right password of an account
# that Django refuses at the login of the administration (no staff flag).
NO_ADMIN_ACCESS = "no_admin_access"
# Every count of failed attempts applies this filter next to the action, and so
# does the anchor of the unlock link: whoever only takes the wrong login page is
# not locked out and raises no alarm (Refs #3330).
IS_FAILED_ATTEMPT = ~Q(detail__contains={"reason": NO_ADMIN_ACCESS})


def day_bounds(day: date) -> tuple[datetime, datetime]:
    """Return timezone-aware ``[00:00, next_day_00:00)`` for ``day``.

    The end is ``start + timedelta(days=1)`` so that calendar days around
    DST transitions have 23 or 25 wall-clock hours. The end is exclusive,
    which avoids microsecond-rounding issues and is btree-index-friendly when
    used as ``timestamp__gte=start, timestamp__lt=end``.
    """
    start = make_aware(datetime.combine(day, time.min))
    end = start + timedelta(days=1)
    return start, end
