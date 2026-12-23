"""Day links at the limits of the calendar and with unusable dates (Refs #3354).

The lists and the start page carry days of the years 2 to 9998, so every
overnight window and time zone conversion fits. A link that names a day outside
these limits, or no real day, opens today, as the start page does already. It
never opens the whole list and never answers with HTTP 500.
"""

import re
from datetime import UTC, date, datetime, time, timedelta
from html import unescape
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

import pytest
from django.contrib.contenttypes.models import ContentType
from django.http import QueryDict
from django.urls import reverse

from core.models import Activity, Event, PersonalDashboardLayout, TimeFilter
from core.services.day_window import list_day_params
from core.services.saved_list_filters import make_definition, mutate_saved_filter, restore_definition

pytestmark = pytest.mark.django_db

NOW = datetime(2026, 6, 22, 8, tzinfo=UTC)
TODAY = date(2026, 6, 22)
FIRST, LAST = date(2, 1, 1), date(9998, 12, 31)
UNUSABLE = ["0001-01-01", "9999-12-31", "2026-02-30", "bogus"]
LISTS = {"event_list": "events", "activity_list": "page"}
WEST, EAST = "Pacific/Pago_Pago", "Pacific/Kiritimati"


@pytest.fixture(autouse=True)
def _fixed_now():
    with patch("django.utils.timezone.now", return_value=NOW):
        yield


@pytest.fixture
def night(facility):
    return TimeFilter.objects.create(facility=facility, label="Nacht", start_time=time(22), end_time=time(8))


def _record(facility, user, target, document_type, moment):
    """One contact and one activity at *moment*."""
    event = Event.objects.create(facility=facility, document_type=document_type, occurred_at=moment)
    activity = Activity.objects.create(
        facility=facility,
        actor=user,
        verb=Activity.Verb.UPDATED,
        target_type=ContentType.objects.get_for_model(target),
        target_id=target.pk,
        occurred_at=moment,
    )
    return {"event_list": event.pk, "activity_list": activity.pk}


def _day_params(raw, shift=None):
    params = {"day_window": "1", "date_from": raw, "date_to": raw}
    return params | {"time_filter": str(shift.pk)} if shift else params


def _query(url):
    return {key: values[0] for key, values in parse_qs(urlsplit(url).query).items()}


@pytest.mark.parametrize("with_shift", [False, True], ids=["whole-day", "night-shift"])
@pytest.mark.parametrize("raw", UNUSABLE)
@pytest.mark.parametrize("route", LISTS)
def test_list_opens_today_for_an_unusable_day(
    client, facility, staff_user, client_identified, doc_type_contact, night, route, raw, with_shift
):
    tonight = datetime(2026, 6, 22, 21, tzinfo=UTC)
    today = _record(facility, staff_user, client_identified, doc_type_contact, tonight)
    _record(facility, staff_user, client_identified, doc_type_contact, tonight - timedelta(days=40))
    client.force_login(staff_user)

    response = client.get(reverse(f"core:{route}"), _day_params(raw, night if with_shift else None))

    assert response.status_code == 200
    assert [row.pk for row in response.context[LISTS[route]]] == [today[route]]
    window = response.context["day_window"]
    assert window["enabled"] and window["date"] == TODAY
    assert window["selected"] == (str(night.pk) if with_shift else "")
    assert response.context["filters"]["date_from"] == response.context["filters"]["date_to"] == TODAY.isoformat()


@pytest.mark.parametrize("dates", ["date_from=bogus&date_to=bogus", "date_from=bogus", "date_to=0001-01-01"])
def test_an_unusable_day_changes_only_the_dates_of_the_link(dates):
    link = QueryDict(f"day_window=1&mine=1&{dates}")
    before = link.dict()

    assert list_day_params(link).dict() == {**_day_params(TODAY.isoformat()), "mine": "1"}
    assert link.dict() == before


@pytest.mark.parametrize(
    "query",
    [
        "date_from=bogus&date_to=bogus",
        "day_window=1",
        "day_window=1&date_from=&date_to=",
        "day_window=1&date_from=2026-06-20&date_to=bogus",
        "day_window=1&date_from=9999-12-31&date_to=2026-06-20",
    ],
)
def test_other_links_keep_their_dates(query):
    """No day selection, no date at all, or one usable date: the period stays as given."""
    link = QueryDict(query)

    assert list_day_params(link) is link


@pytest.mark.parametrize("route", LISTS)
def test_removing_the_period_leaves_the_day_selection(
    client, facility, staff_user, client_identified, doc_type_contact, route
):
    """The chip and emptied date fields drop both dates but keep the marker: that asks for the whole list."""
    records = [
        _record(facility, staff_user, client_identified, doc_type_contact, NOW - timedelta(days=days))[route]
        for days in (0, 40)
    ]
    client.force_login(staff_user)
    url = reverse(f"core:{route}")
    page = client.get(url, _day_params(TODAY.isoformat()))
    chip = next(chip for chip in page.context["active_filters"] if chip["key"] == "period")

    for response in (client.get(chip["remove_url"]), client.get(url, _day_params(""))):
        assert [row.pk for row in response.context[LISTS[route]]] == records
        assert not response.context["day_window"]["enabled"]


@pytest.mark.parametrize("zone", [WEST, "Europe/Berlin", EAST])
@pytest.mark.parametrize("day", [FIRST, date(1999, 12, 31), LAST], ids=str)
def test_every_day_inside_the_limits_opens_as_named(client, facility, staff_user, night, settings, day, zone):
    settings.TIME_ZONE = zone
    PersonalDashboardLayout.objects.create(owner=staff_user, facility=facility, widgets=["day_window"])
    client.force_login(staff_user)
    raw = day.isoformat()
    windows = []
    for route in LISTS:
        response = client.get(reverse(f"core:{route}"), _day_params(raw, night))
        assert response.status_code == 200
        assert not response.context[LISTS[route]]
        windows.append((response.context["day_window"], "date_from"))
    dashboard = client.get(reverse("core:dashboard"), {"date": raw, "time_filter": str(night.pk)})
    windows.append((dashboard.context["day_window"], "date"))

    for window, key in windows:
        assert window["date"] == day
        assert window["selected"] == str(night.pk)
        assert _query(window["prev_url"]).get(key) == (None if day == FIRST else str(day - timedelta(days=1)))
        assert _query(window["next_url"]).get(key) == (None if day == LAST else str(day + timedelta(days=1)))


@pytest.mark.parametrize("zone", [WEST, "Europe/Berlin", EAST])
@pytest.mark.parametrize("raw", ["0001-01-01", "9999-12-31"])
@pytest.mark.parametrize("route", ["zeitstrom", "handover", "zeitstrom_feed_partial"])
def test_timeline_opens_today_for_a_day_outside_the_limits(client, staff_user, night, settings, route, raw, zone):
    settings.TIME_ZONE = zone
    today = NOW.astimezone(ZoneInfo(zone)).date()
    client.force_login(staff_user)

    for selection in ("all", str(night.pk)):
        response = client.get(reverse(f"core:{route}"), {"date": raw, "time_filter": selection})
        assert response.status_code == 200
        assert _query(response.context["prev_url"])["date"] == str(today - timedelta(days=1))


@pytest.mark.parametrize("raw", ["0001-01-01", "9999-12-31"])
@pytest.mark.parametrize("route", ["zeitstrom_watch", "handover_note"])
def test_live_update_answers_for_a_day_outside_the_limits(client, staff_user, night, route, raw):
    client.force_login(staff_user)
    scope = client.get(reverse("core:zeitstrom")).context["zeitstrom_page_scope"]

    response = client.get(
        reverse(f"core:{route}"),
        {"date": raw, "time_filter": str(night.pk), "view": "uebergabe"},
        headers={"X-Zeitstrom-Page-Scope": scope, "X-Zeitstrom-Watch": "1"},
    )

    # 412: the page shows an older state and reloads the part.
    assert response.status_code in (200, 412)


@pytest.mark.parametrize("raw", ["0001-06-15", "9999-06-15"])
def test_timeline_figure_and_its_link_never_count_the_whole_list(
    client, facility, staff_user, client_identified, doc_type_contact, raw
):
    for days in (0, 40, 80):
        _record(facility, staff_user, client_identified, doc_type_contact, NOW - timedelta(days=days))
    client.force_login(staff_user)
    params = {"date": raw, "time_filter": "all"}

    page = client.get(reverse("core:zeitstrom"), params)
    part = client.get(reverse("core:zeitstrom_kpi_partial"), params)

    kpis = page.context["kpis"]
    feed = [item for item in page.context["feed_items"] if item["type"] == "event"]
    linked = client.get(reverse("core:event_list") + "?" + kpis["contacts_params"])
    assert [kpis["contacts_count"], part.context["kpis"]["contacts_count"]] == [len(feed)] * 2
    assert linked.context["events"].paginator.count == len(feed)


@pytest.mark.parametrize("route", ["zeitstrom", "handover"])
def test_timeline_stops_at_the_first_day(client, staff_user, route):
    client.force_login(staff_user)
    url = reverse(f"core:{route}")

    second = client.get(url, {"date": "0002-01-02", "time_filter": "all"})
    first = client.get(url + second.context["prev_url"].removeprefix(url), follow=True)

    assert first.context["target_date"] == FIRST
    assert _query(first.context["next_url"])["date"] == "0002-01-02"
    assert not first.context["prev_url"]
    assert 'aria-label="Vorheriger Tag"' not in first.content.decode()


@pytest.mark.parametrize("raw", ["0001-01-01", "9999-12-31"])
@pytest.mark.parametrize("kind", ["events", "activities"])
def test_saved_day_outside_the_limits_asks_for_a_review(facility, staff_user, kind, raw):
    definition = {"version": 1, "params": _day_params(raw), "fields": []}

    # The review does not suggest another day either.
    assert restore_definition(definition, kind, facility, staff_user, today=TODAY) == ({}, False)


@pytest.mark.parametrize("day_window", [True, False], ids=["day", "free-period"])
@pytest.mark.parametrize("raw", ["1999-12-31", "2026-06-20"])
@pytest.mark.parametrize("kind", ["events", "activities"])
def test_saved_day_opens_the_day_it_was_saved_with(client, facility, staff_user, kind, raw, day_window):
    params = _day_params(raw)
    if not day_window:
        del params["day_window"]
    saved = mutate_saved_filter(
        facility, staff_user, kind, "create", name="Tag", definition=make_definition(kind, params, facility, staff_user)
    )
    client.force_login(staff_user)

    page = client.get(reverse("core:saved_filter_load", kwargs={"list_kind": kind, "pk": saved.pk}), follow=True)

    assert page.context["day_window"]["enabled"] == day_window
    assert page.context["day_window"].get("date") == (date.fromisoformat(raw) if day_window else None)
    assert {key: page.context["filters"].get(key) for key in params} == params
    assert not page.context["saved_filter_ui"]["dirty"]


@pytest.mark.parametrize("day", ["2026-06-22", "2026-06-21"], ids=["today", "yesterday"])
def test_type_filters_of_the_timeline_keep_the_whole_day(client, facility, staff_user, day):
    TimeFilter.objects.create(facility=facility, label="Tagdienst", start_time=time(8), end_time=time(16))
    client.force_login(staff_user)
    url = reverse("core:zeitstrom")
    html = client.get(url, {"date": day, "time_filter": "all"}).content.decode()
    chips = re.findall(r'<a href="([^"]+)"\s+data-testid="zeitstrom-filter-chip"', html)
    assert len(chips) > 1

    opened = [client.get(url + unescape(chip)).context for chip in chips]

    assert [(page["selected_filter_id"], str(page["target_date"])) for page in opened] == [("all", day)] * len(chips)
