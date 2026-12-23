"""Service for building structured handover summaries."""

from django.db.models import Count, Min, TextField
from django.db.models.functions import Cast

from core.models import Client, Event
from core.modules import module_enabled
from core.services.events import enrich_events_with_preview, get_time_range
from core.services.events.feed import window_lookups
from core.services.workitem_visibility import readable_person_filter, workitems_for_read


def _build_shift_metadata(time_filter, start_dt, end_dt):
    """Return (shift_label, shift_range) strings for a shift window."""
    if time_filter:
        shift_label = time_filter.label
        shift_range = f"{start_dt.strftime('%H:%M')} – {end_dt.strftime('%H:%M')}"
    else:
        shift_label = "Ganzer Tag"
        shift_range = "00:00 – 23:59"
    return shift_label, shift_range


def _collect_stats(facility, visible_events, time_range, *, time_filter=None):
    """Aggregate counters for the shift (events, activities, workitems, bans, clients)."""
    events_total = visible_events.count()

    events_by_type = list(
        visible_events.values("document_type__name", "document_type__color")
        .annotate(count=Count("id"))
        # Sorting by the key itself would add it to the grouping and split rows; a row's lowest key does not (#3368).
        .alias(type_key=Min(Cast("document_type_id", TextField())))
        .order_by("-count", "document_type__name", "type_key")
    )

    created = window_lookups(*time_range, "created_at", time_filter=time_filter)
    updated = window_lookups(*time_range, "updated_at", time_filter=time_filter)
    workitems_new = workitems_for_read(facility).filter(**created).count()

    workitems_completed = workitems_for_read(facility).filter(status="done", **updated).count()

    bans_new = visible_events.filter(document_type__system_type="ban").count()

    clients_new = (
        Client.objects.for_facility(facility).filter(is_deleted=False, is_active=True, **created).count()
        if module_enabled(facility, "clients")
        else 0
    )

    return {
        "events_total": events_total,
        "events_by_type": events_by_type,
        "workitems_new": workitems_new,
        "workitems_completed": workitems_completed,
        "bans_new": bans_new,
        "clients_new": clients_new,
    }


def _collect_highlights(facility, visible_events, time_range, user, *, time_filter=None):
    """Combine crisis/ban events and urgent tasks into a sorted highlights list."""
    crisis_events = (
        visible_events.filter(document_type__system_type="crisis")
        .select_related("document_type", "client", "created_by")
        .order_by("-occurred_at", "-pk")[:10]
    )

    ban_events = (
        visible_events.filter(document_type__system_type="ban")
        .select_related("document_type", "client", "created_by")
        .order_by("-occurred_at", "-pk")[:10]
    )

    urgent_tasks = (
        workitems_for_read(facility)
        .filter(
            priority__in=["urgent", "important"], **window_lookups(*time_range, "created_at", time_filter=time_filter)
        )
        .select_related("client", "assigned_to")
        .order_by("-created_at", "-pk")[:10]
    )

    highlights = []
    for e in crisis_events:
        highlights.append({"type": "crisis", "time": e.occurred_at, "object": e})
    for e in ban_events:
        highlights.append({"type": "ban", "time": e.occurred_at, "object": e})
    for wi in urgent_tasks:
        highlights.append({"type": "task", "time": wi.created_at, "object": wi})
    highlights.sort(key=lambda h: h["time"], reverse=True)

    # Enrich event highlights with preview fields
    event_highlights = [
        {"type": h["type"], "occurred_at": h["time"], "object": h["object"]}
        for h in highlights
        if h["type"] in ("crisis", "ban")
    ]
    if event_highlights:
        enrich_events_with_preview(event_highlights, user)

    return highlights


def build_handover_summary(facility, target_date, time_filter, user, *, time_filters=None):
    """Build structured handover summary for a shift.

    Args:
        facility: Facility instance
        target_date: date object
        time_filter: TimeFilter instance (or None for full day)
        user: User instance (for sensitivity checks)

    Returns dict with keys: shift_label, shift_range, date, stats, highlights

    Refs #1139: Die Übergabe enthält bewusst keine allgemeine Aufgabenliste
    mehr. Offene Aufgaben mit Handlungsbedarf gehören in die Aufgaben-Fokusbox
    (#1128) bzw. die Aufgabenübersicht; übergaberelevante Aufgaben erscheinen
    schichtbezogen in ``highlights``.
    """
    start_dt, end_dt = get_time_range(target_date, time_filter, time_filters=time_filters)
    shift_label, shift_range = _build_shift_metadata(time_filter, start_dt, end_dt)

    time_range = (start_dt, end_dt)
    visible_events = Event.objects.visible_to(user).filter(
        readable_person_filter(facility),
        facility=facility,
        is_deleted=False,
        **window_lookups(*time_range, time_filter=time_filter),
    )

    stats = _collect_stats(facility, visible_events, time_range, time_filter=time_filter)
    highlights = _collect_highlights(facility, visible_events, time_range, user, time_filter=time_filter)

    return {
        "shift_label": shift_label,
        "shift_range": shift_range,
        "date": target_date,
        "stats": stats,
        "highlights": highlights,
    }
