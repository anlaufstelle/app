"""Content-free history status for anonymised person pages (Refs #2524)."""

from collections import Counter

from core.models import EventHistory
from core.services.events.history_diff import is_redaction_marker


def pending_history_count(client):
    """Count versions that still contain values, including held versions."""
    return pending_history_counts(client.facility_id, (client,))[client.pk]


def pending_history_counts(facility_id, clients):
    """Count retained history for the anonymised people on one results page."""
    client_ids = [client.pk for client in clients if client.anonymized_at is not None]
    counts = Counter()
    if not client_ids:
        return counts
    rows = (
        EventHistory.objects.filter(event__facility_id=facility_id, event__client_id__in=client_ids)
        .order_by()
        .values_list("event__client_id", "data_before", "data_after")
    )
    for client_id, before, after in rows.iterator():
        if any(payload and not is_redaction_marker(payload) for payload in (before, after)):
            counts[client_id] += 1
    return counts
