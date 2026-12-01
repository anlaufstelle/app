"""Service for ban detection."""

import logging
from datetime import date

from django.db.models import OuterRef, Subquery
from django.utils import timezone

from core.models import Client, DocumentType, Event
from core.services.compliance import user_can_see_document_type, user_can_see_field
from core.services.file_vault import safe_decrypt
from core.services.workitem_visibility import readable_person_filter

logger = logging.getLogger(__name__)


def _user_may_see_grund(user, event):
    """Whether *user* may view the ban reason for *event*.

    Conservative default: when no user context is available, the reason
    must NOT be revealed. Callers without an authenticated user should
    pass ``user=None`` explicitly.
    """
    if user is None:
        return False
    return user_can_see_field(user, event.document_type.sensitivity, field_sensitivity="")


def _collect_active_bans(events, user, *, include_client_in_result):
    """Filter *events* to active bans and shape them for templates.

    Shared between :func:`get_active_bans` (facility scope) and
    :func:`get_active_bans_for_client` (per-client scope). The reason
    field (``grund``) is only decrypted if *user* is allowed to see it.
    """
    today = timezone.localdate()
    active_bans = []

    for event in events:
        data = event.data_json or {}
        active, bis_date, grund = _project_ban_data(
            data,
            today=today,
            may_see_grund=_user_may_see_grund(user, event),
        )
        if not active:
            continue

        entry = {
            "event": event,
            "grund": grund,
            "bis_datum": bis_date,
        }
        if include_client_in_result:
            entry["client"] = event.client

        active_bans.append(entry)

    return active_bans


def _project_ban_data(data, *, today, may_see_grund):
    """Project active/expiry/reason values for the safety banner."""

    aktiv_raw = safe_decrypt(data.get("aktiv", False), default=False)
    if not aktiv_raw:
        return False, None, ""

    bis_raw = safe_decrypt(data.get("bis", ""), default="")
    bis_date = None
    if bis_raw:
        try:
            bis_date = date.fromisoformat(str(bis_raw))
            if bis_date < today:
                return False, None, ""
        except (ValueError, TypeError):
            # Defekt gespeichertes Datum -> als "kein Ablauf" behandeln,
            # aber fuer die Diagnose protokollieren (Refs #1011).
            logger.debug("Ungueltiges Ban-'bis'-Datum ignoriert: %r", bis_raw)

    grund = safe_decrypt(data.get("grund", ""), default="") if may_see_grund else ""
    return True, bis_date, grund


def get_active_bans(facility, user=None):
    """Determine active bans for a facility.

    A ban is considered active when:
    - DocumentType system_type="ban"
    - Event is not deleted
    - Field "Aktiv" is truthy
    - Field "Bis" is empty or >= today

    If *user* is given, the ban reason (grund) is only included when the
    user's role permits viewing the document type's sensitivity level.
    Without a *user* the reason is redacted.
    """
    if user is not None and "clients" not in user.facility_features:
        return []
    ban_doc_types = DocumentType.objects.for_facility(facility).filter(system_type="ban", is_active=True)

    if not ban_doc_types.exists():
        return []

    events = (
        Event.objects.for_facility(facility)
        .filter(readable_person_filter(), document_type__in=ban_doc_types, is_deleted=False)
        .select_related("client", "document_type")
        .order_by("-occurred_at")
    )

    return _collect_active_bans(events, user, include_client_in_result=True)


def active_ban_client_ids(facility, clients):
    """Return the pks of those *clients* that have an active ban.

    Same visibility as :func:`get_active_bans` (active ban type, readable person,
    live event, ``aktiv``/``bis`` projection), restricted to the supplied people.
    The reason is never read.
    """
    ids = [c.pk for c in clients]
    if not ids:
        return set()

    ban_doc_types = DocumentType.objects.for_facility(facility).filter(system_type="ban", is_active=True)
    # The scalar lookup lets PostgreSQL use the document-type index before checking person liveness.
    readable_clients = (
        Client.objects.for_facility(facility).active().filter(pk=OuterRef("client_id")).order_by().values("is_active")
    )
    events = (
        Event.objects.for_facility(facility)
        .filter(Subquery(readable_clients), client_id__in=ids, document_type__in=ban_doc_types, is_deleted=False)
        .order_by()
    )

    today = timezone.localdate()
    banned = set()
    for client_id, data in events.values_list("client_id", "data_json"):
        active, _bis, _grund = _project_ban_data(data or {}, today=today, may_see_grund=False)
        if active:
            banned.add(client_id)
    return banned


def get_active_bans_for_client(client, user=None):
    """Determine active bans for a single client.

    Same role-based reason redaction as :func:`get_active_bans`. Callers
    that render the result for a UI should always pass ``request.user``;
    omitting it conservatively redacts the reason.
    """
    facility = client.facility

    ban_doc_types = DocumentType.objects.for_facility(facility).filter(system_type="ban", is_active=True)

    if not ban_doc_types.exists():
        return []

    events = (
        Event.objects.for_facility(facility)
        .filter(readable_person_filter(), client=client, document_type__in=ban_doc_types, is_deleted=False)
        .select_related("client", "document_type")
        .order_by("-occurred_at")
    )

    return _collect_active_bans(events, user, include_client_in_result=False)


def active_ban_event_ids(facility):
    """Use the safety banner's exact active/expiry and person-liveness rules."""
    return [ban["event"].pk for ban in get_active_bans(facility)]


def can_filter_active_bans(facility, user, document_type=None):
    """Only offer the banner's full set when every active ban type is readable."""
    if "clients" not in user.facility_features:
        return False
    ban_types = list(
        DocumentType.objects.for_facility(facility)
        .filter(system_type=DocumentType.SystemType.BAN, is_active=True)
        .only("id", "sensitivity")
    )
    return (
        bool(ban_types)
        and all(user_can_see_document_type(user, item) for item in ban_types)
        and (document_type is None or any(item.pk == document_type.pk for item in ban_types))
    )
