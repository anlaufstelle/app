"""Read quick-exit values and their persisted revision in one snapshot."""

from typing import Any

from django.conf import settings
from django.http import HttpRequest
from django.utils.crypto import salted_hmac

from core.models import User
from core.models.settings import DEFAULT_QUICK_EXIT_URL


def account_key(user_id: int) -> str:
    """Opaque key of an account: the browser tells accounts apart without learning their ID."""
    return salted_hmac("core.quick_exit.account", str(user_id), algorithm="sha256").hexdigest()[:20]


def archive_key(facility_id: int) -> str:
    """Opaque key of an archived facility: two archives of one account stay apart."""
    return salted_hmac("core.quick_exit.archive", str(facility_id), algorithm="sha256").hexdigest()[:20]


def quick_exit_state(request: HttpRequest, *, archived: bool = False) -> dict[str, Any]:
    """Only the signed-in account's facility; archive callers open its RLS scope."""
    user = request.user
    user_id = user.pk
    facility_id = getattr(user, "facility_id", None)
    if not facility_id or user_id is None:
        return {}
    fields = [
        "facility__quick_exit_revision",
        "facility__is_active",
        "show_quick_exit_button",
        "facility__settings__shoulder_surfing_protection_enabled",
        "facility__settings__privacy_screen_on_blur",
    ]
    # The archive path reads no target, even temporarily inside its RLS scope.
    if not archived:
        fields.append("facility__settings__quick_exit_url")
    row = User.objects.filter(pk=user_id, facility_id=facility_id).values_list(*fields).first()
    if row is None:
        return {}
    revision, active, button, enabled, privacy_screen = row[:5]
    # The middleware may have read the archive flag before another transaction
    # reactivated the facility. Such a block page must revalidate, not publish
    # an archive state carrying the revision of the now active facility.
    if archived and active:
        return {}
    archived = not active
    enabled = enabled is not False
    if getattr(settings, "DEMO_MODE", False):
        button = request.session.get("show_quick_exit_button", True)
    # The button depends on the account, so a stored state names both its facility
    # and its account. Revisions are only compared within the same pair.
    state = {
        "account": account_key(user_id),
        "revision": revision,
        "enabled": enabled,
        "button": enabled and button,
        "privacyScreen": bool(privacy_screen),
    }
    if archived:
        state["archived"] = True
        state["archive"] = archive_key(facility_id)
    else:
        state["scope"] = str(facility_id)
        state["url"] = row[5] or DEFAULT_QUICK_EXIT_URL
    return state
