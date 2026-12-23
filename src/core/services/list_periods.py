"""Calendar period state and links shared by the record lists."""

from calendar import monthrange
from datetime import date, timedelta
from decimal import Decimal
from urllib.parse import urlencode

from django.utils import timezone
from django.utils.formats import date_format
from django.utils.translation import gettext as _

PERIOD_KEYS = ("range", "date_from", "date_to")
PERIOD_PRESETS = ("today", "this_week", "this_month", "last_month")


def period_date(value):
    try:
        parsed = date.fromisoformat(value)
    except (ValueError, TypeError):
        return None
    # Leave room for overnight windows and timezone conversion at both ends.
    return parsed if 1 < parsed.year < 9999 else None


def _reversed_days(filters, prefix=""):
    start, end = period_date(filters.get(prefix + "date_from")), period_date(filters.get(prefix + "date_to"))
    return bool(start and end and start > end)


def is_reversed_period(filters, prefix=""):
    """Whether both days, or both bounds of a field condition, are usable and the end lies before the start.

    No record lies in such a period. Lists keep both days and stay empty instead
    of dropping them and showing everything (#3354).
    """
    return _reversed_days(filters, prefix) or bool(reversed_field_bounds(filters, prefix + "f."))


def reversed_field_bounds(filters, prefix="f."):
    """Kinds ("date", "number") of the resolved field conditions whose upper bound lies below the lower one."""
    kinds = set()
    for kind, low, high, convert in (("date", ".from", ".to", date.fromisoformat), ("number", ".min", ".max", Decimal)):
        for key, value in filters.items():
            if key.startswith(prefix) and key.endswith(low):
                upper = filters.get(key.removesuffix(low) + high)
                if value and upper and convert(value) > convert(upper):
                    kinds.add(kind)
    return kinds


def reversed_period_reasons(filters, prefix=""):
    """Why a list with reversed days or bounds is empty, in the words of the activity list."""
    field_kinds = reversed_field_bounds(filters, prefix + "f.")
    reasons = []
    if _reversed_days(filters, prefix) or "date" in field_kinds:
        reasons.append(_("Das Bis-Datum liegt vor dem Von-Datum."))
    if "number" in field_kinds:
        reasons.append(_("Der Bis-Wert ist kleiner als der Von-Wert."))
    return reasons


def _preset_dates(preset, today):
    """Return (start, end) of a known period preset, else None."""
    if preset == "today":
        return today, today
    if preset == "this_week":
        start = today - timedelta(days=today.weekday())
        return start, start + timedelta(days=6)
    if preset == "this_month":
        return today.replace(day=1), today.replace(day=monthrange(today.year, today.month)[1])
    if preset == "last_month":
        end = today.replace(day=1) - timedelta(days=1)
        return end.replace(day=1), end
    return None


def resolve_list_period(params, *, today=None):
    """Normalize list period presets and explicit local dates."""
    today = today or timezone.localdate()
    state = {}
    start, end = period_date(params.get("date_from")), period_date(params.get("date_to"))
    preset = params.get("range")
    preset_dates = _preset_dates(preset, today)
    # Preset and explicit dates exclude each other: dates the user gave are never
    # replaced silently. A pair that merely repeats the preset's own days (what
    # the previous form re-sent) keeps following the preset.
    if preset_dates and (not (start or end) or (start, end) == preset_dates):
        start, end = preset_dates
        state["range"] = preset
    if start:
        state["date_from"] = start.isoformat()
    if end:
        state["date_to"] = end.isoformat()
    return state


def period_url_params(filters):
    """URL parameters that reproduce a resolved state.

    A preset stands for its own days, so the computed dates are left out; the
    link then keeps meaning the preset when it is opened later.
    """
    params = dict(filters)
    if "range" in params:
        params.pop("date_from", None)
        params.pop("date_to", None)
    return params


def _short_date(value, today):
    fmt = _("d.m.") if value.year == today.year else _("d.m.Y")
    return date_format(value, fmt)


def period_text(filters, *, today=None):
    today = today or timezone.localdate()
    labels = {
        "today": _("Heute"),
        "this_week": _("Diese Woche"),
        "this_month": _("Dieser Monat"),
        "last_month": _("Letzter Monat"),
    }
    if filters.get("range") in labels:
        return labels[filters["range"]]
    start, end = period_date(filters.get("date_from")), period_date(filters.get("date_to"))
    if start and end:
        return f"{_short_date(start, today)}–{_short_date(end, today)}"
    if start:
        return _("ab %(date)s") % {"date": _short_date(start, today)}
    return _("bis %(date)s") % {"date": _short_date(end, today)}


def period_segments(filters, *, base_url, date_input_id=None, today=None):
    """Segment Heute | Woche | Monat | Zeitraum plus the extra 'last month' choice.

    A preset link replaces the dates; the active preset's link switches it off.
    'Zeitraum' turns an active preset into the same explicit days, so nothing
    the user sees is lost; without a preset it leads to the date fields.
    """
    today = today or timezone.localdate()
    rest = {key: value for key, value in filters.items() if key not in PERIOD_KEYS}
    active_preset = filters.get("range")

    def preset_segment(key, label):
        active = active_preset == key
        return {
            "key": key,
            "label": label,
            "active": active,
            "url": _url(base_url, rest if active else {**rest, "range": key}),
            "htmx": True,
        }

    segments = [
        preset_segment("today", _("Heute")),
        preset_segment("this_week", _("Woche")),
        preset_segment("this_month", _("Monat")),
    ]
    if active_preset:
        start, end = _preset_dates(active_preset, today)
        custom_url = _url(base_url, {**rest, "date_from": start.isoformat(), "date_to": end.isoformat()})
    elif date_input_id:
        dates = {k: filters[k] for k in ("date_from", "date_to") if k in filters}
        custom_url = f"{_url(base_url, {**rest, **dates})}#{date_input_id}"
    if active_preset or date_input_id:
        segments.append(
            {
                "key": "custom",
                "label": _("Zeitraum"),
                "active": not active_preset and ("date_from" in filters or "date_to" in filters),
                "url": custom_url,
                "htmx": bool(active_preset),
            }
        )
    return segments, preset_segment("last_month", _("Letzter Monat"))


def _url(base_url, params):
    return f"{base_url}?{urlencode(params, doseq=True)}" if params else base_url
