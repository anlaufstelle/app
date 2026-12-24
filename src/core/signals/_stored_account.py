"""What a ``save()`` of an account is about to overwrite (Refs #3356)."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from core.models import User


def values_to_overwrite(instance: User, columns: Iterable[str], update_fields: Iterable[str] | None) -> dict[str, Any]:
    """The stored values of those *columns* that this ``save()`` writes; empty for a new account.

    With ``update_fields`` the other columns stay as they are, whatever the
    instance holds: it may be older than the last change of the account, and a
    comparison would report that change as taken back.

    The row stays locked until the ``UPDATE``: ``User.save`` runs in a
    transaction. Otherwise a change committed in between would be overwritten
    without being noticed. The ``UPDATE`` takes the same lock right afterwards,
    so the order of the locks does not change.
    """
    written = [
        name
        for name in columns
        # ``update_fields`` accepts the column name of a foreign key as well.
        if update_fields is None or name in update_fields or f"{name}_id" in update_fields
    ]
    if not instance.pk or not written:
        return {}
    return User.objects.select_for_update(no_key=True).filter(pk=instance.pk).values(*written).first() or {}
