"""One rule for naming the account behind a record in lists (Refs #2997)."""

from django.utils.translation import gettext_lazy

# What a cell shows instead of a name; the column service uses the same texts.
ACCOUNT_STATE_TEXT = {
    "missing": gettext_lazy("Nicht angegeben"),
    "unavailable": gettext_lazy("Nicht verfügbar"),
}


def account_label(user, facility_id):
    """Return ``(state, name)`` for ``user`` shown next to a record of ``facility_id``.

    ``missing``: the record has no account; deleted accounts are set to NULL.
    ``unavailable``: the account belongs to another facility or to none (system
    administration), so its name stays hidden from the record's facility.
    ``value``: display name, else full name, else username. List ordering uses the
    same order (``core.services.list_ordering``), so sorted columns read sorted.
    """
    if user is None:
        return "missing", None
    if user.facility_id is None or user.facility_id != facility_id:
        return "unavailable", None
    return "value", str(user)
