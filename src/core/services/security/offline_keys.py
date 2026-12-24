"""Offline key lifetime policy (Refs #2528) and the marks of a key (Refs #3361)."""

from contextlib import suppress

from django.utils.crypto import salted_hmac

from core.models import Facility, Settings, User
from core.models.settings import DEFAULT_SESSION_ABSOLUTE_HOURS


def offline_key_max_age(facility: Facility | None) -> int:
    """Return the absolute session cap in seconds, including the model default."""
    hours = DEFAULT_SESSION_ABSOLUTE_HOURS
    if facility is not None:
        with suppress(Settings.DoesNotExist):
            hours = facility.settings.session_absolute_hours
    return hours * 3600


def _mark(purpose: str, *parts: str) -> str:
    return salted_hmac(f"core.offline.{purpose}.v1", "|".join(parts), algorithm="sha256").hexdigest()[:32]


def offline_account_mark(user: User) -> str:
    """Return an opaque mark of the account (Refs #3361).

    Devices are shared. The browser writes this mark to every entry it encrypts
    and thereby knows whose entry it cannot open. The mark names nobody and
    opens nothing: only the server can compute it.

    The mark stays the same as long as ``SECRET_KEY`` does. Changes to the
    account do not touch it, but a replaced server key gives every account
    another one, while the key of the device, made of password and salt, stays
    as it is. A different mark therefore never proves another account. The
    device compares marks only for entries its key does not open, and a
    transfer states the mark of the sign-in whose key opened the entry, not the
    one stored with it.
    """
    return _mark("account", str(user.pk))


def offline_key_state_mark(user: User) -> str:
    """Return an opaque mark of what the key is made of: password and salt.

    A role change, a move or an own password change replaces the salt. A reset
    by somebody else only replaces the password, so both are part of it.
    ``user.password`` is the stored hash, never the password itself. Like the
    mark of the account it also changes with ``SECRET_KEY``, and with a stored
    hash that is computed anew for the same password; the device therefore
    tries the key first and asks this mark only about entries it cannot open.
    """
    return _mark("key_state", str(user.pk), user.offline_key_salt, user.password)
