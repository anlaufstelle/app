"""Calendar-day and shift links for the start page and occurrence lists."""

from datetime import timedelta
from uuid import UUID

from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _

from core.services.events.feed import get_time_range
from core.services.list_periods import PERIOD_KEYS, period_date
from core.services.zeitstrom_display import format_shift_window


def selected_list_day(params):
    if params.get("day_window") != "1":
        return None
    day = period_date(params.get("date_from"))
    return day if day == period_date(params.get("date_to")) else None


def list_day_params(query):
    """Let a day link without a usable date open today instead of the whole list.

    Emptied date fields are no such link. A saved definition does not pass here:
    its check has to refuse the day, not suggest today.
    """
    dates = [query.get("date_from"), query.get("date_to")]
    if query.get("day_window") != "1" or not any(dates) or any(period_date(value) for value in dates):
        return query
    query = query.copy()
    query["date_from"] = query["date_to"] = timezone.localdate().isoformat()
    return query


def link_names_missing_shift(params, applied_id):
    """Whether a link names a shift the page could not apply (Refs #3344).

    A deleted, a switched-off and a foreign shift and an unreadable value all
    look the same here. *applied_id* is the canonical ID of the shift the page
    uses, or whatever stands for the whole day.
    """
    requested = params.get("time_filter")
    if requested in (None, "", "all"):
        return False
    try:
        return str(UUID(requested)) != applied_id
    except ValueError:
        return True


def _list_params(day, shift_id):
    date_value = day.isoformat()
    params = {"day_window": "1", "date_from": date_value, "date_to": date_value}
    if shift_id:
        params["time_filter"] = shift_id
    return params


def _controls(day, selection, shifts, url_for):
    shifts = [shift for shift in shifts if shift.is_active]
    choices = [{"value": "", "label": _("Ganzer Tag"), "url": url_for(day, "")}]
    selected = choices[0]
    for shift in shifts:
        shift_id = str(shift.pk)
        window = format_shift_window(*get_time_range(day, shift, time_filters=shifts))
        choice = {"value": shift_id, "label": f"{shift.label} · {window}", "url": url_for(day, shift_id)}
        choices.append(choice)
        if shift_id == selection:
            selected = choice

    prev_day, next_day = day - timedelta(days=1), day + timedelta(days=1)
    return {
        "date": day,
        "prev_url": url_for(prev_day, selected["value"]) if prev_day.year > 1 else "",
        "next_url": url_for(next_day, selected["value"]) if next_day.year < 9999 else "",
        "selected": selected["value"],
        "selected_label": selected["label"],
        "choices": choices,
    }


def list_day_window(route, params, shifts):
    rest = {name: value for name, value in params.items() if name not in (*PERIOD_KEYS, "day_window", "time_filter")}

    def url_for(day, shift_id):
        return reverse(route, query=rest | _list_params(day, shift_id))

    if day := selected_list_day(params):
        return {
            **_controls(day, params.get("time_filter"), shifts, url_for),
            "enabled": True,
            "off_url": reverse(route, query=rest or {"no_default": "1"}),
        }
    day = period_date(params.get("date_from")) or timezone.localdate()
    selected = params.get("time_filter")
    shift_id = selected if any(shift.is_active and str(shift.pk) == selected for shift in shifts) else ""
    return {"enabled": False, "enable_url": url_for(day, shift_id)}


def dashboard_day_window(params, shifts):
    day = period_date(params.get("date")) or timezone.localdate()

    def url_for(day, shift_id):
        return reverse("core:dashboard", query={"date": day.isoformat(), "time_filter": shift_id or "all"})

    controls = _controls(day, params.get("time_filter"), shifts, url_for)
    shift_id = controls["selected"]
    list_params = _list_params(day, shift_id)
    controls["destinations"] = (
        {
            "key": "zeitstrom",
            "label": _("Zeitstrom"),
            "url": reverse("core:zeitstrom", query={"date": day.isoformat(), "time_filter": shift_id or "all"}),
        },
        {"key": "events", "label": _("Ereignisse"), "url": reverse("core:event_list", query=list_params)},
        {"key": "activities", "label": _("Aktivitäten"), "url": reverse("core:activity_list", query=list_params)},
    )
    return controls
