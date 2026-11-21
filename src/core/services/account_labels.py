"""Account labels with the facility boundary used by record lists."""


def account_label(account, facility_id):
    """Return the visible name only for an account in the current facility."""
    return str(account) if account is not None and account.facility_id == facility_id else None
