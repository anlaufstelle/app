"""Select visible Zeitstrom activities before applying filters and pagination."""

from django.db.models import Q

from core.models import Activity, Client, TimeFilter
from core.services.account_labels import visible_account_q
from core.services.dashboard.activity import TARGET_TYPE_LABELS
from core.services.day_window import selected_list_day
from core.services.events.feed import activities_for_feed_read, event_targets_for_activity
from core.services.events.list_filters import _date_value, filter_occurrence_window


def activity_object_types(user):
    labels = TARGET_TYPE_LABELS.copy()
    if "clients" not in user.facility_features:
        labels.pop("client")
    if "workitems" not in user.facility_features:
        labels.pop("workitem")
    if not user.is_staff_or_above or "cases" not in user.facility_features:
        labels.pop("case")
    if not user.is_staff_or_above or "goals" not in user.facility_features:
        labels.pop("milestone")
    return labels


def active_time_filters(facility):
    return TimeFilter.objects.for_facility(facility).filter(is_active=True)


def activity_list(facility, user, params):
    queryset = activities_for_feed_read(facility, user)
    object_types = activity_object_types(user)

    shifts = list(active_time_filters(facility))
    filters = {}
    start = _date_value(params.get("date_from"))
    end = _date_value(params.get("date_to"))
    if start:
        filters["date_from"] = start.isoformat()
    if end:
        filters["date_to"] = end.isoformat()
    day_window = selected_list_day(params) is not None
    if day_window:
        filters["day_window"] = "1"
    shift = next((shift for shift in shifts if str(shift.pk) == params.get("time_filter")), None)
    if shift:
        filters["time_filter"] = str(shift.pk)

    verb = params.get("verb")
    if verb in Activity.Verb.values:
        filters["verb"] = verb
        queryset = queryset.filter(verb=verb)
    object_type = params.get("object_type")
    if object_type in object_types:
        filters["object_type"] = object_type
        queryset = queryset.filter(target_type__model=object_type)

    q = params.get("q", "")[:150].strip()
    if q:
        people = Client.objects.for_facility(facility).filter(is_active=True, is_deleted=False, pseudonym__icontains=q)
        events = event_targets_for_activity(facility, user).filter(client__in=people, is_anonymous=False)
        actor = visible_account_q("actor__", facility) & (
            Q(actor__first_name__icontains=q) | Q(actor__first_name="", actor__username__icontains=q)
        )
        queryset = queryset.filter(
            actor
            | Q(target_type__model="client", target_id__in=people.values("pk"))
            | Q(target_type__model="event", target_id__in=events.values("pk"))
        )

    invalid_dates = bool(start and end and start > end)
    queryset = (
        queryset.none()
        if invalid_dates
        else filter_occurrence_window(queryset, start, end, shift, day_window=day_window, time_filters=shifts)
    )
    return queryset.order_by("-occurred_at", "-pk"), {
        "filters": filters,
        "q": q,
        "verbs": Activity.Verb.choices,
        "object_types": object_types,
        "shifts": shifts,
        "selected_shift": shift,
        "invalid_dates": invalid_dates,
        "filter_entity": "activity",
    }
