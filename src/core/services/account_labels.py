"""One rule for naming the account behind a record in lists (Refs #2997)."""

from django.db.models import Q
from django.utils.translation import gettext_lazy

from core.models import User

# What a cell shows instead of a name; the column service uses the same texts.
ACCOUNT_STATE_TEXT = {
    "missing": gettext_lazy("Nicht angegeben"),
    "unavailable": gettext_lazy("Nicht verfügbar"),
}


def account_visible(role, account_facility_id, facility_id):
    return role != User.Role.SUPER_ADMIN and account_facility_id is not None and account_facility_id == facility_id


def visible_account_q(relation, facility):
    """SQL form of :func:`account_visible` for ``relation`` (for example ``"created_by__"``).

    Search, filters and ordering use it so a hidden name changes neither hits nor order.
    """
    return Q(**{relation + "facility": facility}) & ~Q(**{relation + "role": User.Role.SUPER_ADMIN})


ACCOUNT_NAME_FIELDS = frozenset({"username", "display_name", "first_name", "last_name"})


def account_name_relation(model, path):
    """Return the account relation (``"requested_by__"``) a lookup reads a name from, else ``None``."""
    *relations, name = path.split("__")
    if not relations or name not in ACCOUNT_NAME_FIELDS:
        return None
    for part in relations:
        model = model._meta.get_field(part).related_model
        if model is None:
            return None
    return "__".join(relations) + "__" if model is User else None


def account_label(user, facility_id):
    """Return ``(state, name)`` for ``user`` shown next to a record of ``facility_id``.

    ``missing``: the record has no account; deleted accounts are set to NULL.
    ``unavailable``: the account is a system admin or belongs to a different
    facility, so the record's facility cannot see its name.
    ``value``: display name, else full name, else username. List ordering uses the
    same order (``core.services.list_ordering``), so sorted columns read sorted.
    """
    if user is None:
        return "missing", None
    if not account_visible(user.role, user.facility_id, facility_id):
        return "unavailable", None
    return "value", str(user)


def account_text(user, facility_id):
    """Plain-text form of :func:`account_label`, with the column service's state texts."""
    state, name = account_label(user, facility_id)
    return name if state == "value" else str(ACCOUNT_STATE_TEXT[state])


# Audit detail keys that store an account name, with the relation they name.
_AUDIT_NAME_KEYS = (("username", "user"), ("actor_username", "actor"))


def facility_audit_detail(entry):
    """``entry.detail`` as the entry's facility may see it, stored rows unchanged."""
    detail = dict(entry.detail or {})
    for key, relation in _AUDIT_NAME_KEYS:
        account = getattr(entry, relation)
        if key in detail and account is not None and account_label(account, entry.facility_id)[0] != "value":
            detail[key] = str(ACCOUNT_STATE_TEXT["unavailable"])
    return detail
