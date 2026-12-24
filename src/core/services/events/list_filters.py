"""Validated metadata filters for the facility contacts list."""

from datetime import timedelta
from urllib.parse import urlencode
from uuid import UUID

from django.db.models import Count, F, Field, Max, Min, Value
from django.db.models.functions import Collate, TruncDate
from django.db.models.lookups import PostgresOperatorLookup
from django.utils import timezone
from django.utils.translation import gettext as _
from psycopg.types.multirange import Multirange
from psycopg.types.range import Range

from core.constants import PERSON_LIST_COLLATION
from core.models import Case, Client, DocumentType, Event, TimeFilter
from core.modules import module_enabled
from core.services.case import cases_with_live_client
from core.services.compliance import allowed_sensitivities_for_user
from core.services.dashboard.search import MIN_QUERY_LENGTH, event_search_queryset
from core.services.day_window import selected_list_day
from core.services.events.feed import (
    enrich_events_with_preview,
    events_for_feed_read,
    get_time_range,
    window_lookups,
)
from core.services.field_filters import apply_field_filters, field_filter_chips, resolve_field_filters, without_chip
from core.services.list_periods import period_date as _date_value
from core.services.list_periods import period_segments, period_text, resolve_list_period
from core.services.list_periods import period_url_params as event_list_url_params
from core.services.system.bans import active_ban_event_ids, can_filter_active_bans
from core.services.user_access import manageable_users
from core.services.workitem_visibility import readable_person_filter

FIXED_EXCLUSIONS = {
    "doc_type.not": ("document_types", "document_type_id"),
    "created_by.not": ("creators", "created_by_id"),
}


# Upper bound of one person or case search of the contacts filter (#3343).
FILTER_CHOICE_LIMIT = 30


def event_filter_clients(facility):
    """People the contacts filter can select: active, not in the trash, module enabled."""
    if not module_enabled(facility, "clients"):
        return Client.objects.none()
    return Client.objects.for_facility(facility).filter(is_deleted=False, is_active=True)


def event_filter_cases(facility, user):
    """Cases the contacts filter can select: live cases of live people, staff roles only."""
    if not (user.is_staff_or_above and module_enabled(facility, "cases")):
        return Case.objects.none()
    return cases_with_live_client().for_facility(facility)


def _matching(queryset, field, query):
    """Records whose *field* contains the query. PostgreSQL text holds no NUL, so a query with one has no match."""
    if "\x00" in query:
        return queryset.none()
    return queryset.filter(**{f"{field}__ilike": query}) if query else queryset


def _limited(queryset):
    """The first ``FILTER_CHOICE_LIMIT`` records and whether the queryset holds more."""
    records = list(queryset[: FILTER_CHOICE_LIMIT + 1])
    return records[:FILTER_CHOICE_LIMIT], len(records) > FILTER_CHOICE_LIMIT


def search_event_filter_clients(facility, query):
    """Selectable people whose pseudonym contains the query, see ``_limited``."""
    queryset = _matching(event_filter_clients(facility), "pseudonym", query)
    return _limited(queryset.only("id", "pseudonym").order_by(Collate("pseudonym", PERSON_LIST_COLLATION), "pk"))


def search_event_filter_cases(facility, user, query):
    """Selectable cases whose title contains the query, see ``_limited``."""
    queryset = _matching(event_filter_cases(facility, user), "title", query)
    return _limited(queryset.only("id", "title").order_by(Collate("title", PERSON_LIST_COLLATION), "pk"))


def _requested(queryset, params, key, *fields):
    """Load only the record a filter link asks for; nothing for missing or malformed IDs."""
    try:
        identifier = UUID(str(params.get(key, "")))
    except (ValueError, TypeError, AttributeError):
        return []
    return list(queryset.filter(pk=identifier).only("id", *fields))


def event_list_options(facility, user, params=None):
    """Return tenant-scoped filter choices without document contents.

    People and cases are searched through their own endpoints (#3343); here
    they hold only the selectable record requested in ``params``, so filter
    validation and chip names resolve without loading every person and case.
    """
    return {
        "document_types": DocumentType.objects.for_facility(facility)
        .filter(entity_type=DocumentType.EntityType.EVENT, sensitivity__in=allowed_sensitivities_for_user(user))
        .only("id", "name", "sensitivity", "is_active", "facility_id", "system_type"),
        "clients": _requested(event_filter_clients(facility), params, "client", "pseudonym") if params else [],
        "cases": _requested(event_filter_cases(facility, user), params, "case", "title") if params else [],
        "creators": manageable_users(facility).only("id", "username", "display_name", "first_name", "last_name"),
        "time_filters": TimeFilter.objects.for_facility(facility),
    }


def resolve_event_list_filters(params, facility, user, *, today=None, options=None):
    """Normalize invalid, missing and inaccessible IDs identically."""
    today = today or timezone.localdate()
    options = options if options is not None else event_list_options(facility, user, params)
    state = resolve_list_period(params, today=today)
    day_window = selected_list_day(params)
    if day_window:
        state.pop("range", None)
        state["day_window"] = "1"
    choices = {
        "doc_type": "document_types",
        "client": "clients",
        "created_by": "creators",
        "time_filter": "time_filters",
    }
    if user.is_staff_or_above and module_enabled(facility, "cases"):
        choices["case"] = "cases"
    for key, option_key in choices.items():
        try:
            identifier = int(params.get(key, "")) if key == "created_by" else UUID(params.get(key, ""))
        except (ValueError, TypeError, AttributeError):
            continue
        if any(
            item.pk == identifier and (key != "time_filter" or not day_window or item.is_active)
            for item in options[option_key]
        ):
            state[key] = str(identifier)
    for key, (option_key, _field) in FIXED_EXCLUSIONS.items():
        supplied = params.getlist(key) if hasattr(params, "getlist") else params.get(key, [])
        supplied = supplied if isinstance(supplied, list) else [supplied]
        if supplied:
            selected = [str(item.pk) for item in options[option_key] if str(item.pk) in supplied]
            if selected:
                state[key] = selected
    if params.get("mine") == "1":
        state["mine"] = "1"
    if module_enabled(facility, "clients") and params.get("anonymous") in ("yes", "no"):
        state["anonymous"] = params["anonymous"]
    if params.get("created_via") in Event.CreatedVia.values:
        state["created_via"] = params["created_via"]
    query = params.get("q", "").strip()
    if query:
        state["q"] = query
    document_type = (
        next((item for item in options["document_types"] if str(item.pk) == state["doc_type"]), None)
        if "doc_type" in state
        else None
    )
    state.update(resolve_field_filters(params, document_type, user))
    if params.get("active_bans") == "1" and can_filter_active_bans(facility, user, document_type):
        state["active_bans"] = "1"
    return state


class _InShiftWindows(PostgresOperatorLookup):
    postgres_operator = "<@"


def filter_occurrence_window(queryset, start, end, shift=None, *, day_window=False, time_filters=None):
    """Filter an occurrence queryset using calendar dates or a configured shift.

    Pass the loaded *time_filters*: shift bounds on clock change days depend on
    the other shifts, and a long period would read them again for each change.
    """
    if day_window and start is not None and start == end:
        # Same window and boundary rule as the Zeitstrom for this day and shift.
        bounds = get_time_range(start, shift, time_filters=time_filters)
        return queryset.filter(**window_lookups(*bounds, time_filter=shift))
    if shift is not None:
        return _apply_shift(queryset, shift, start, end, time_filters)
    if start:
        queryset = queryset.filter(occurred_at__gte=get_time_range(start)[0])
    if end:
        queryset = queryset.filter(occurred_at__lte=get_time_range(end)[1])
    return queryset


def _apply_shift(queryset, shift, start, end, time_filters):
    """Use feed windows, including DST and overnight start-day semantics.

    PostgreSQL multiranges avoid a growing OR expression for long periods.
    Only days within the remaining events' bounds need windows; this also
    avoids allocating ranges for arbitrary empty periods supplied in GET.
    A btree index cannot serve the multirange operator, so the aggregate and
    the final filter additionally carry plain range bounds.
    """
    bounded = queryset
    # One day of margin on both sides covers overnight windows and DST shifts.
    if start:
        bounded = bounded.filter(occurred_at__gte=get_time_range(start)[0] - timedelta(days=1))
    if end:
        bounded = bounded.filter(occurred_at__lte=get_time_range(end)[1] + timedelta(days=1))
    bounds = bounded.aggregate(first=Min("occurred_at"), last=Max("occurred_at"))
    if bounds["first"] is None:
        return queryset.none()
    first = timezone.localdate(bounds["first"])
    if shift.start_time > shift.end_time:
        first -= timedelta(days=1)
    last = timezone.localdate(bounds["last"])
    first = max(first, start) if start else first
    last = min(last, end) if end else last
    windows = []
    while first <= last:
        window_start, window_end = get_time_range(first, shift, time_filters=time_filters)
        windows.append(Range(window_start, window_end, "[)"))
        first += timedelta(days=1)
    if not windows:
        return queryset.none()
    return queryset.filter(
        occurred_at__gte=min(window.lower for window in windows),
        occurred_at__lt=max(window.upper for window in windows),
    ).filter(_InShiftWindows(F("occurred_at"), Value(Multirange(windows), output_field=Field())))


def event_list_queryset(facility, user, filters, *, options=None):
    """Load list columns only, reusing the feed visibility and global search."""
    queryset = (
        Event.objects.for_facility(facility).visible_to(user).filter(readable_person_filter(facility), is_deleted=False)
    )
    query = filters.get("q", "")
    if query:
        if len(query) < MIN_QUERY_LENGTH:
            queryset = queryset.none()
        else:
            queryset = queryset.filter(pk__in=event_search_queryset(facility, user, query).values("pk"))
    for key, field in {"doc_type": "document_type_id", "client": "client_id", "created_by": "created_by_id"}.items():
        if filters.get(key):
            queryset = queryset.filter(**{field: filters[key]})
    for key, (_option_key, field) in FIXED_EXCLUSIONS.items():
        if filters.get(key):
            queryset = queryset.exclude(**{f"{field}__in": filters[key]})
    if filters.get("case") and user.is_staff_or_above and module_enabled(facility, "cases"):
        queryset = queryset.filter(case_id=filters["case"])
    if filters.get("mine"):
        queryset = queryset.filter(created_by=user)
    if filters.get("anonymous"):
        queryset = queryset.filter(is_anonymous=filters["anonymous"] == "yes")
    if filters.get("created_via"):
        queryset = queryset.filter(created_via=filters["created_via"])
    if filters.get("active_bans"):
        queryset = queryset.filter(pk__in=active_ban_event_ids(facility))
    if filters.get("doc_type") and any(key.startswith("f.") for key in filters):
        document_type = DocumentType.objects.for_facility(facility).filter(pk=filters["doc_type"]).first()
        if document_type is None:
            return queryset.none()
        queryset = apply_field_filters(queryset, document_type, user, filters)
    start, end = _date_value(filters.get("date_from")), _date_value(filters.get("date_to"))
    day_window = filters.get("day_window") == "1"
    shift_id = filters.get("time_filter")
    shift = time_filters = None
    if shift_id:
        options = options if options is not None else event_list_options(facility, user)
        time_filters = options["time_filters"]
        shift = next((item for item in time_filters if str(item.pk) == shift_id), None)
    # Legacy service callers can pass an unresolved shift. The quick mode
    # still has an explicit calendar day to apply when its shift is unavailable.
    if not shift_id or shift is not None or day_window:
        queryset = filter_occurrence_window(
            queryset, start, end, shift, day_window=day_window, time_filters=time_filters
        )
    related = ["document_type", "client", "created_by"]
    columns = [
        "id",
        "occurred_at",
        "is_anonymous",
        "document_type__id",
        "document_type__name",
        "client__id",
        "client__pseudonym",
        "created_by__id",
        "created_by__username",
        "created_by__display_name",
        "created_by__first_name",
        "created_by__last_name",
    ]
    if user.is_staff_or_above and module_enabled(facility, "cases"):
        related.append("case")
        columns.extend(["case__id", "case__title", "case__is_deleted"])
    return queryset.select_related(*related).only(*columns).order_by("-occurred_at", "-pk")


def event_list_day_groups(queryset, page_events):
    """Group page rows by local day, counting the full filtered result for those days."""
    groups = {}
    for event in page_events:
        day = timezone.localdate(event.occurred_at)
        groups.setdefault(day, {"day": day, "events": []})["events"].append(event)
    if not groups:
        return []
    # Constrain the raw timestamp so the facility/date index can exclude earlier pages.
    page_start = get_time_range(min(groups))[0]
    page_end = get_time_range(max(groups))[1]
    counts = (
        queryset.order_by()
        .filter(occurred_at__range=(page_start, page_end))
        .annotate(day=TruncDate("occurred_at", tzinfo=timezone.get_current_timezone()))
        .filter(day__in=groups)
        .values("day")
        .annotate(count=Count("pk"))
    )
    for row in counts:
        groups[row["day"]]["count"] = row["count"]
    for group in groups.values():
        # A row deleted between the page query and the aggregate must not leave a heading without a number.
        group.setdefault("count", len(group["events"]))
    return list(groups.values())


def event_list_page_contents(facility, user, page_events):
    """Reload only page contents through the feed read boundary, preserving list order."""
    page_ids = [event.pk for event in page_events]
    if not page_ids:
        return []
    readable = (
        events_for_feed_read(facility, user)
        .filter(pk__in=page_ids)
        .select_related("document_type", "client", "created_by", "case")
    )
    by_id = {event.pk: event for event in readable}
    events = [by_id[pk] for pk in page_ids if pk in by_id]
    enrich_events_with_preview([{"type": "event", "object": event} for event in events], user)
    return events


def event_list_params_from_zeitstrom(state):
    """Carry the resolved feed day and supported metadata filters to the list."""
    day = state.target_date.isoformat()
    params = {"date_from": day, "date_to": day}
    if state.doc_type_id:
        params["doc_type"] = state.doc_type_id
    if state.time_filter is not None:
        params["time_filter"] = state.time_filter_id
    return params


def _url(base_url, params):
    return f"{base_url}?{urlencode(params, doseq=True)}" if params else base_url


def _without(params, *keys):
    return {key: value for key, value in params.items() if key not in keys}


def _option_text(items, identifier, attribute):
    item = next((item for item in items if str(item.pk) == identifier), None)
    return str(getattr(item, attribute) if attribute else item) if item is not None else identifier


def event_list_exclusion_controls(filters, options):
    return [
        {
            "name": key,
            "label": label,
            "id": key.replace(".", "-"),
            "selected": filters.get(key, []),
            "options": options[FIXED_EXCLUSIONS[key][0]],
        }
        for key, label in (
            ("doc_type.not", _("Dokumentationstyp ausschließen")),
            ("created_by.not", _("Erfassendes Konto ausschließen")),
        )
    ]


def event_list_active_filters(filters, options, *, base_url, today=None, fields=()):
    """One chip per active filter; each carries the URL that drops exactly that filter.

    The counter of the filter button is the length of this list. A retained
    list query stays visible and clearable after moving global search to the header.
    """
    today = today or timezone.localdate()
    params = event_list_url_params(filters)
    chips = []

    def add(key, text, drop, value=None):
        chips.append({"key": key, "text": text, "remove_url": _url(base_url, without_chip(params, drop, value))})

    if filters.get("q"):
        add("q", _("Suche: %(query)s") % {"query": filters["q"]}, ("q",))
    if "range" in filters or "date_from" in filters or "date_to" in filters:
        add(
            "period",
            _("Zeitraum: %(period)s") % {"period": period_text(filters, today=today)},
            ("range", "date_from", "date_to"),
        )
    named = (
        ("doc_type", _("Typ"), "document_types", "name"),
        ("client", _("Person"), "clients", "pseudonym"),
        ("case", _("Fall"), "cases", "title"),
        ("time_filter", _("Schicht"), "time_filters", "label"),
        ("created_by", _("Erfasst von"), "creators", None),
    )
    for key, label, option_key, attribute in named:
        if filters.get(key):
            value = _option_text(options.get(option_key, []), filters[key], attribute)
            drop = [key]
            if key == "doc_type":
                drop.extend(name for name in filters if name.startswith("f."))
            add(key, f"{label}: {value}", drop)
    for key, label, attribute in (
        ("doc_type.not", _("ohne Typ: %(value)s"), "name"),
        ("created_by.not", _("nicht erfasst von: %(value)s"), None),
    ):
        for value in filters.get(key, []):
            option_key, _field = FIXED_EXCLUSIONS[key]
            add(key, label % {"value": _option_text(options[option_key], value, attribute)}, (key,), value)
    if filters.get("anonymous"):
        label = _("Anonym")
        value = _("ja") if filters["anonymous"] == "yes" else _("nein")
        add("anonymous", f"{label}: {value}", ("anonymous",))
    if filters.get("mine"):
        add("mine", _("Nur meine"), ("mine",))
    if filters.get("created_via"):
        add(
            "created_via",
            _("Nur Strichliste") if filters["created_via"] == Event.CreatedVia.TALLY else _("Ohne Strichliste"),
            ("created_via",),
        )
    if filters.get("active_bans"):
        add("active_bans", _("Nur gültige Hausverbote"), ("active_bans",))
    for chip in field_filter_chips(fields, filters):
        add(chip["keys"][0], chip["label"], chip["keys"], chip.get("value"))
    return chips


def event_list_period_segments(filters, *, base_url, today=None):
    return period_segments(filters, base_url=base_url, date_input_id="event-date_from", today=today)
