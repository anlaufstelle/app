"""Service for building unified activity feeds."""

from datetime import UTC, datetime, time, timedelta
from urllib.parse import urlencode

from django.contrib.contenttypes.models import ContentType
from django.db.models import Count, F, OuterRef, Q, Subquery
from django.db.models.functions import TruncHour
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import ngettext

from core.constants import FEED_MAX_PER_TYPE
from core.models import Activity, Case, Client, Event, TimeFilter, WorkItem
from core.modules import facility_features
from core.services.compliance import user_can_see_field
from core.services.config.block_order import fields_by_type_in_block_order
from core.services.dynamic_data import option_label_map
from core.services.file_vault import safe_decrypt
from core.services.workitem_visibility import readable_person_filter, workitems_for_read


def _is_imaginary(naive_dt, tzinfo):
    """True, wenn diese Wanduhrzeit in dieser Zone nicht existiert (Refs #2057).

    Am Vorstelltag springt die Uhr (Europe/Berlin: 2026-03-29 02:00 -> 03:00);
    die uebersprungene Stunde ist eine Luecke. Der kanonische Test dafuer
    (PEP 495) ist die Rundreise ueber UTC: existiert die Wanduhrzeit nicht,
    kommt eine andere zurueck.
    """
    aware = naive_dt.replace(tzinfo=tzinfo)
    return aware.astimezone(UTC).astimezone(tzinfo).replace(tzinfo=None) != naive_dt


def _is_ambiguous(naive_dt, tzinfo):
    """True, wenn diese Wanduhrzeit in dieser Zone zweimal auftritt (Refs #2057).

    Am Rueckfalltag laeuft die Uhr zurueck (Europe/Berlin: 2026-10-25
    03:00 -> 02:00); dieselbe Wanduhrzeit steht dann fuer zwei Instants, die
    sich im UTC-Offset unterscheiden. Nur fuer solche Zeiten hat ``fold``
    ueberhaupt eine Wirkung. Voraussetzung: ``naive_dt`` ist nicht imaginaer
    (in der Luecke unterscheiden sich die Offsets ebenfalls) — die Aufrufer
    pruefen ``_is_imaginary`` zuerst.
    """
    return naive_dt.replace(tzinfo=tzinfo, fold=0).utcoffset() != naive_dt.replace(tzinfo=tzinfo, fold=1).utcoffset()


def _resolve_window_end(naive_start, naive_end, start_dt):
    """Fensterende nach der DST-Semantik aus #2057 auf einen Instant aufloesen."""
    tzinfo = timezone.get_current_timezone()
    if _is_imaginary(naive_end, tzinfo):
        # Vorstelltag: die Wanduhrzeit gibt es nicht -> Dauer-ab-Start. Die
        # nominale Dauer ist die Differenz der beiden naiven Wanduhrzeiten,
        # also die Dauer an einem DST-freien Referenztag.
        #
        # Addiert wird auf der UTC-Achse und danach zurueck normalisiert:
        # ``aware + timedelta`` rechnet in lokaler Wanduhrarithmetik und
        # lieferte sonst ``02:45+01:00`` — den richtigen Instant unter einer
        # lokalen Zeit, die an diesem Tag nicht existiert. ``case.handover``
        # rendert ``end_dt`` direkt per ``strftime``; die Fachkraft saehe
        # dann eine Uhrzeit, die die Uhr nie angezeigt hat.
        return (start_dt.astimezone(UTC) + (naive_end - naive_start)).astimezone(tzinfo)
    if _is_ambiguous(naive_end, tzinfo):
        # Rueckfalltag: ``fold=1`` waehlt die ZWEITE Okkurrenz der doppelten
        # Stunde.
        return timezone.make_aware(naive_end.replace(fold=1))
    # Eindeutige Zeit: unveraendert wie vor #2057. ``fold=1`` waere zwar
    # instantgleich, aendert aber die Objektdarstellung (Pickle, ``==``
    # gegen einen frisch gebauten Wert) an jedem normalen Tag.
    return timezone.make_aware(naive_end)


def shift_window_covers(start_dt, end_dt, moment):
    """Compare [start, end) in UTC so Python respects both folds of a repeated hour."""
    moment_utc = moment.astimezone(UTC)
    return start_dt.astimezone(UTC) <= moment_utc < end_dt.astimezone(UTC)


def window_lookups(start_dt, end_dt, field="occurred_at", *, time_filter=None):
    """Shifts exclude the end. Calendar days include their last microsecond."""
    upper = "lt" if time_filter is not None else "lte"
    return {f"{field}__gte": start_dt, f"{field}__{upper}": end_dt}


def _resolve_shift_start(naive_start, time_filter, time_filters):
    """Use the predecessor's second occurrence only for a shared boundary.

    A window without a duration ends nowhere and is never a predecessor.
    """
    zone = timezone.get_current_timezone()
    start = timezone.make_aware(naive_start)
    if not _is_ambiguous(naive_start, zone):
        return start
    if _is_imaginary(naive_start, zone):
        # Normalize a skipped clock time to the same instant as the outgoing end.
        return start.astimezone(UTC).astimezone(zone)
    if time_filters is None:
        shared = (
            time_filter.facility_id is not None
            and TimeFilter.objects.for_facility(time_filter.facility_id)
            .filter(is_active=True, end_time=time_filter.start_time)
            .exclude(start_time=F("end_time"))
            .exclude(pk=time_filter.pk)
            .exists()
        )
    else:
        shared = any(
            other.pk != time_filter.pk
            and other.is_active
            and other.start_time != other.end_time
            and other.end_time == time_filter.start_time
            for other in time_filters
        )
    return start.replace(fold=1) if time_filter.is_active and shared else start


def _end_at_next_shift_start(end_dt, naive_end, time_filter, time_filters):
    """Give contested time to the shift that starts (#3339).

    A skipped or repeated end can resolve to an instant after the start of a
    shift that begins at or after that end on the clock. The earliest such
    start then ends this shift. It can lie before the start of this shift, which
    then holds no time on that day; the caller settles its bounds. Shifts that
    overlap on the clock keep their bounds.
    """
    # The offset depends on ``fold`` for a skipped end as well. Any other end
    # is unique and must not cost a query.
    if not time_filter.is_active or not _is_ambiguous(naive_end, timezone.get_current_timezone()):
        return end_dt
    if time_filters is None:
        if time_filter.facility_id is None:
            return end_dt
        time_filters = list(TimeFilter.objects.for_facility(time_filter.facility_id).filter(is_active=True))
    # A shift that holds no time on this day never decides alone: a skipped start
    # does not resolve before a skipped end, and in the repeated hour a displaced
    # shift does not start before the one that displaces it.
    earliest = end_dt
    for other in time_filters:
        if not other.is_active or other.start_time == other.end_time:
            continue
        naive_start = datetime.combine(naive_end.date(), other.start_time)
        if naive_start < naive_end:
            naive_start += timedelta(days=1)
        next_start = _resolve_shift_start(naive_start, other, time_filters)
        earliest = min(earliest, next_start, key=lambda moment: moment.astimezone(UTC))
    return earliest


def get_time_range(target_date, time_filter=None, *, time_filters=None):
    """Return local bounds for a calendar day or a shift starting on target_date.

    Days include 00:00 through 23:59:59.999999. Shifts exclude the end,
    even when it falls on the following day. Keep the actual end instant
    for display, live context markers and handover deadlines.

    A repeated end uses the second occurrence (#2057). A shift starting at
    that boundary shares it, while a standalone start keeps the first one.
    A skipped end follows the nominal duration on the UTC axis. For example,
    a Berlin night shift ending at 02:45 changes over at 03:45 in spring.
    Either end gives way to a shift that starts earlier than that, but at or
    after the end on the clock (#3339).

    A skipped start moves forward and can pass an end that exists: in spring
    02:45-03:15 starts at 03:45. A shift can also end at a next start that lies
    before its own. Such a shift drops out for that day and gets its end as both
    bounds, so that they never run backwards (#3353).

    Pass the loaded *time_filters* to avoid queries on clock change days.
    """
    if time_filter is None:
        naive_start = datetime.combine(target_date, time.min)
        naive_end = datetime.combine(target_date, time.max)
        start_dt = timezone.make_aware(naive_start)
    else:
        naive_start = datetime.combine(target_date, time_filter.start_time)
        end_date = target_date + timedelta(days=1) if time_filter.start_time > time_filter.end_time else target_date
        naive_end = datetime.combine(end_date, time_filter.end_time)
        start_dt = _resolve_shift_start(naive_start, time_filter, time_filters)
        if time_filter.start_time == time_filter.end_time:
            # Both bounds on one instant, also inside the repeated autumn hour.
            return start_dt, start_dt
    end_dt = _resolve_window_end(naive_start, naive_end, start_dt)
    if time_filter is not None:
        end_dt = _end_at_next_shift_start(end_dt, naive_end, time_filter, time_filters)
        if end_dt.astimezone(UTC) < start_dt.astimezone(UTC):
            start_dt = end_dt
    return start_dt, end_dt


def events_for_feed_read(facility, user):
    """Share the event/person read boundary between feed cards and watch projections."""
    return event_targets_for_activity(facility, user).filter(is_deleted=False)


def last_contact_time(facility, user):
    """Annotate an already scoped, active person with their latest visible contact."""
    contacts = (
        Event.objects.for_facility(facility)
        .visible_to(user)
        .filter(client_id=OuterRef("pk"), is_deleted=False)
        .order_by("-occurred_at")
    )
    return Subquery(contacts.values("occurred_at")[:1])


def event_targets_for_activity(facility, user):
    """Activity history keeps readable event targets after they enter the trash."""
    targets = Event.objects.for_facility(facility).filter(readable_person_filter(facility))
    return targets.visible_to(user) if user is not None else targets


def activities_for_feed_read(facility, user):
    """Exclude activities whose person, task, case or event target cannot be read."""
    from core.services.case.cases import cases_with_live_client

    activities = Activity.objects.for_facility(facility)
    features = facility_features(facility)
    staff_visibility = user is None or user.is_staff_or_above
    if "clients" not in features:
        activities = activities.exclude(target_type__model="client")
    if not staff_visibility or "cases" not in features:
        activities = activities.exclude(target_type__model="case")
    if not staff_visibility or "goals" not in features:
        activities = activities.exclude(target_type__model__in=("outcomegoal", "milestone")).exclude(
            Q(context__has_key="action") & Q(context__action=Activity.Action.MILESTONE_DELETED)
        )
    visible_event_ids = event_targets_for_activity(facility, user).values_list("pk", flat=True)
    visible_person_ids = (
        Client.objects.for_facility(facility).filter(is_deleted=False, is_active=True).values_list("pk", flat=True)
    )
    visible_workitem_ids = workitems_for_read(facility).values_list("pk", flat=True)
    visible_case_ids = cases_with_live_client().for_facility(facility).values_list("pk", flat=True)
    for model, visible_ids in (
        (Event, visible_event_ids),
        (Client, visible_person_ids),
        (WorkItem, visible_workitem_ids),
        (Case, visible_case_ids),
    ):
        target_type = ContentType.objects.get_for_model(model)
        activities = activities.exclude(Q(target_type=target_type) & ~Q(target_id__in=visible_ids))
    return activities


def build_tally_feed_groups(facility, start_dt, end_dt, user, document_type_id=None, *, time_filter=None):
    """Aggregate every visible tally-origin entry before either feed cap.

    Match build_tally_summary's origin and visibility contract, including
    disabled types. UTC buckets keep repeated local hours distinct (#2661).
    """
    tallies = Event.objects.visible_to(user).filter(
        readable_person_filter(facility),
        facility=facility,
        is_deleted=False,
        created_via=Event.CreatedVia.TALLY,
        **window_lookups(start_dt, end_dt, time_filter=time_filter),
    )
    if document_type_id:
        tallies = tallies.filter(document_type_id=document_type_id)
    rows = (
        tallies.annotate(hour=TruncHour("occurred_at", tzinfo=UTC))
        .values("hour", "document_type_id", "document_type__name")
        .annotate(count=Count("id"))
        .order_by("hour", "document_type__name", "document_type_id")
    )
    groups = {}
    for row in rows:
        hour = row["hour"]
        if hour not in groups:
            start = timezone.localtime(hour)
            end = timezone.localtime(hour + timedelta(hours=1))
            day = start.date().isoformat()
            params = {"date_from": day, "date_to": day, "created_via": Event.CreatedVia.TALLY.value}
            groups[hour] = {
                "key": hour.strftime("%Y%m%d%H"),
                "start": start,
                "end": end,
                "total": 0,
                "types": [],
                "url": reverse("core:event_list") + "?" + urlencode(params),
            }
        group = groups[hour]
        group["total"] += row["count"]
        group["types"].append(
            {"id": str(row["document_type_id"]), "name": row["document_type__name"], "count": row["count"]}
        )
    return list(groups.values())


def feed_sort_key(item, *, time_key="occurred_at"):
    """Order by the minute shown on the card, then by when the entry was recorded.

    Event times come from the form at minute precision, activities carry the
    exact instant. Comparing raw timestamps put a deletion above every contact
    recorded later in the same minute, and contacts sharing a minute came back
    in database order. ``recorded_at`` breaks those ties in recording order.
    """
    shown = item[time_key].astimezone(UTC)
    recorded = item.get("recorded_at") or shown
    return shown.replace(second=0, microsecond=0), recorded.astimezone(UTC)


def cap_feed_items(items, *, time_key="occurred_at"):
    """Reserve room for complete hour groups, then merge in the capped rows."""

    def key(item):
        return feed_sort_key(item, time_key=time_key)

    groups = [item for item in items if item["type"] == "tally_group"]
    entries = sorted(
        (item for item in items if item["type"] != "tally_group"),
        key=key,
        reverse=True,
    )[: max(0, FEED_MAX_PER_TYPE - len(groups))]
    return sorted(entries + groups, key=key, reverse=True)


def _feed_events(facility, start_dt, end_dt, user, include_all, document_type_id, time_filter):
    """Event branch of the feed, including complete tally groups (#2661).

    Exclude bans when loading all types to avoid duplicates with bans feed.
    The document-type filter runs in the query, before the cap, so older
    matches are not cut off by newer events of other types.
    """
    events_qs = events_for_feed_read(facility, user).filter(**window_lookups(start_dt, end_dt, time_filter=time_filter))
    if include_all:
        events_qs = events_qs.exclude(document_type__system_type="ban")
    if document_type_id:
        events_qs = events_qs.filter(document_type_id=document_type_id)
    events = (
        events_qs.exclude(created_via=Event.CreatedVia.TALLY)
        .select_related("document_type", "client", "created_by")
        .order_by("-occurred_at", "-created_at", "-pk")[:FEED_MAX_PER_TYPE]
    )
    groups = build_tally_feed_groups(facility, start_dt, end_dt, user, document_type_id, time_filter=time_filter)
    return [
        {"type": "event", "occurred_at": e.occurred_at, "recorded_at": e.created_at, "object": e} for e in events
    ] + [{"type": "tally_group", "occurred_at": group["start"], "object": group} for group in groups]


def activity_person_label(activity):
    """Person shown in the activity column, from already prefetched targets."""
    target = activity.target
    if isinstance(target, Client):
        return target.pseudonym
    if isinstance(target, Event) and target.client:
        return target.client.pseudonym
    return ""


def _feed_activities(facility, window, user, include_all):
    """Activity-Zweig des Feeds (Refs #1892, Extraktion aus ``build_feed_items``)."""
    from core.services.dashboard.activity import activity_target_prefetch

    activities_qs = activities_for_feed_read(facility, user).filter(**window)
    # In mixed feed: exclude 'created' activities (redundant with first-class object cards)
    if include_all:
        activities_qs = activities_qs.exclude(verb=Activity.Verb.CREATED)

    activities = (
        activities_qs.select_related("actor", "target_type")
        .prefetch_related(activity_target_prefetch())
        .order_by("-occurred_at", "-pk")[:FEED_MAX_PER_TYPE]
    )
    items = []
    for activity in activities:
        activity.feed_person = activity_person_label(activity)
        items.append({"type": "activity", "occurred_at": activity.occurred_at, "object": activity})
    return items


def _feed_workitems(facility, window):
    """WorkItem-Zweig des Feeds (Refs #1892, Extraktion aus ``build_feed_items``)."""
    workitems = (
        workitems_for_read(facility)
        .filter(**window)
        .select_related("client", "assigned_to")
        .order_by("-created_at", "-pk")[:FEED_MAX_PER_TYPE]
    )
    return [{"type": "workitem", "occurred_at": wi.created_at, "object": wi} for wi in workitems]


def _feed_bans(facility, window, user, *, exclude_tally=False):
    """Ban-Zweig des Feeds (Refs #1892, Extraktion aus ``build_feed_items``)."""
    bans_qs = events_for_feed_read(facility, user)
    if exclude_tally:
        bans_qs = bans_qs.exclude(created_via=Event.CreatedVia.TALLY)
    bans = (
        bans_qs.filter(document_type__system_type="ban", **window)
        .select_related("document_type", "client", "created_by")
        .order_by("-occurred_at", "-created_at", "-pk")[:FEED_MAX_PER_TYPE]
    )
    return [{"type": "ban", "occurred_at": e.occurred_at, "recorded_at": e.created_at, "object": e} for e in bans]


def build_feed_items(
    facility, target_date, feed_type, time_filter=None, user=None, document_type_id=None, *, time_filters=None
):
    """Build a unified feed of events, activities, work items, and bans for a given date.

    *user* is required for sensitivity-based event visibility — without it the
    feed includes events whose existence the caller is not allowed to know
    about (#522). Callers must always pass ``request.user``.

    *document_type_id* restricts the event cards to one document type; the
    other card kinds (activities, work items, bans) are not affected.

    Refs #1892: je Feed-Sorte ein eigener ``_feed_<sorte>``-Builder; hier
    bleiben nur Zweig-Auswahl, Merge und Sortierung.
    """
    start_dt, end_dt = get_time_range(target_date, time_filter, time_filters=time_filters)
    window = window_lookups(start_dt, end_dt, time_filter=time_filter)
    created = window_lookups(start_dt, end_dt, "created_at", time_filter=time_filter)
    include_all = feed_type == "" or feed_type == "all"

    events_list = (
        _feed_events(facility, start_dt, end_dt, user, include_all, document_type_id, time_filter)
        if feed_type == "events" or include_all
        else []
    )
    activities_list = (
        _feed_activities(facility, window, user, include_all) if feed_type == "activities" or include_all else []
    )
    workitems_list = _feed_workitems(facility, created) if feed_type == "workitems" or include_all else []
    bans_list = (
        _feed_bans(facility, window, user, exclude_tally=include_all) if feed_type == "bans" or include_all else []
    )

    return cap_feed_items(events_list + activities_list + workitems_list + bans_list)


#: Returned by ``safe_decrypt`` for a corrupt token; never a stored value.
_UNDECRYPTABLE = object()
_ENCRYPTED_PLACEHOLDER = "[verschlüsselt]"


def _format_preview_value(value, ft):
    """Format a data_json value for preview display."""
    if ft.field_type == "boolean":
        return _("Ja") if value else _("Nein")

    if ft.field_type == "select" and ft.options_json and isinstance(value, str):
        return option_label_map(ft.options_json).get(value, value)

    if ft.field_type == "multi_select" and ft.options_json and isinstance(value, list):
        label_map = option_label_map(ft.options_json)
        return ", ".join(label_map.get(v, str(v)) for v in value)

    if isinstance(value, dict):
        # File-Marker (Stufe A: einzelnes Attachment, Stufe B: Liste mit Versionen)
        # treten in `data_json` fuer File-Felder auf (siehe services/event.py:250-267).
        # Sie wuerden sonst als rohes Dict-Repr im Preview landen — Privacy-Leak
        # (UUIDs sichtbar) und UX-Bug (Refs #670).
        if value.get("__file__"):
            return _("[Datei]")
        if value.get("__files__"):
            count = len(value.get("entries") or [])
            return ngettext("[%(n)d Datei]", "[%(n)d Dateien]", count) % {"n": count}
        return safe_decrypt(value, default=_ENCRYPTED_PLACEHOLDER)

    return str(value)


def _build_event_preview_fields(event, field_templates, user):
    """Refs #1160: ``(preview_fields, expanded_fields)`` fuer ein Event bauen.

    Aus :func:`enrich_events_with_preview` herausgezogen. Wirkungs-identisch:

    - Nicht sichtbare und leere Felder werden übersprungen.
    - Eine Nein-Antwort aus der Strichliste wird angezeigt.
    - ``expanded_fields`` enthaelt alle uebrigen Felder (inkl. textarea),
      ``preview_fields`` bleibt kompakt (max. 3, keine textarea) — Refs #707.
    """
    doc_sensitivity = event.document_type.sensitivity
    data = event.data_json or {}
    preview_fields = []
    expanded_fields = []

    for ft in field_templates:
        if not ft.show_in_read_views:
            continue
        if not user_can_see_field(user, doc_sensitivity, ft.sensitivity):
            continue
        # Encrypted values are stored as an envelope dict, which is never
        # empty or falsy. Decrypt first so the empty and boolean checks see the
        # stored value: an encrypted ``False`` must not preview as "Ja".
        value = safe_decrypt(data.get(ft.slug), default=_UNDECRYPTABLE)
        if value is _UNDECRYPTABLE:
            formatted = _ENCRYPTED_PLACEHOLDER
        else:
            if value is None or value == "":
                continue
            if isinstance(value, list) and len(value) == 0:
                continue
            if (
                ft.field_type == "boolean"
                and not value
                and not (ft.is_required and event.created_via == Event.CreatedVia.TALLY)
            ):
                continue
            formatted = _format_preview_value(value, ft)
        entry = {"label": ft.name, "value": formatted, "is_textarea": ft.field_type == "textarea"}
        expanded_fields.append(entry)
        # Preview bleibt kompakt (max 3 Felder, keine textareas);
        # Expanded zeigt alles inkl. textarea, damit Notizen ohne
        # Detail-Klick lesbar sind (Refs #707).
        if ft.field_type != "textarea" and len(preview_fields) < 3:
            preview_fields.append(entry)

    return preview_fields, expanded_fields


#: Feed item types that carry an Event. ``crisis`` comes from the handover
#: highlights (Refs #3362); field visibility is still checked per field.
_PREVIEW_ITEM_TYPES = ("event", "ban", "crisis")


def enrich_events_with_preview(feed_items, user):
    """Attach preview_fields to each event, ban and crisis item in feed_items."""
    dt_ids = {item["object"].document_type_id for item in feed_items if item["type"] in _PREVIEW_ITEM_TYPES}
    if not dt_ids:
        return

    # #1713: Vorschau-Feldreihenfolge = globale Block-Sequenz je DocumentType
    # (identisch zur Formular-Reihenfolge), damit die Feed-Vorschau nicht anders
    # sortiert als das Event-Formular. Ein flaches ``order_by("sort_order")``
    # würde gruppierte Felder unter neuer Semantik scrambeln.
    dt_fields = {
        dt_id: [assignment.field_template for assignment in fields]
        for dt_id, fields in fields_by_type_in_block_order(dt_ids).items()
    }

    for item in feed_items:
        if item["type"] not in _PREVIEW_ITEM_TYPES:
            continue

        event = item["object"]
        preview_fields, expanded_fields = _build_event_preview_fields(
            event, dt_fields.get(event.document_type_id, []), user
        )
        event.preview_fields = preview_fields
        event.expanded_fields = expanded_fields
