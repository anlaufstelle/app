from datetime import UTC, date, datetime, time, timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from core.models import Activity, Event, PersonalDashboardLayout, TimeFilter
from core.services.events.feed import get_time_range
from core.services.saved_list_filters import make_definition, restore_definition
from core.services.zeitstrom_display import format_shift_window

pytestmark = pytest.mark.django_db


def query_of(url):
    return {key: values[0] for key, values in parse_qs(urlsplit(url).query).items()}


@pytest.mark.parametrize(
    ("route", "other_filter", "ordering"),
    [
        ("event_list", {"mine": "1"}, "-own:base:occurred_at"),
        ("activity_list", {"verb": "created"}, "own:base:occurred_at"),
    ],
)
def test_list_day_window_can_switch_day_and_clear_only_time(
    client, facility, other_facility, staff_user, route, other_filter, ordering
):
    night = TimeFilter.objects.create(facility=facility, label="Nacht", start_time=time(20), end_time=time(2, 45))
    foreign = TimeFilter.objects.create(
        facility=other_facility, label="Fremde Schicht", start_time=time(7), end_time=time(10)
    )
    day = "2026-10-24"
    context_params = {**other_filter, "sort": ordering, "no_default": "1"}
    params = {**context_params, "day_window": "1", "date_from": day, "date_to": day, "time_filter": str(night.pk)}
    client.force_login(staff_user)
    url = reverse(f"core:{route}")

    initial = client.get(url, context_params).context["day_window"]
    assert not initial["enabled"]
    assert query_of(initial["enable_url"])["day_window"] == "1"
    response = client.get(url, params)
    window = response.context["day_window"]
    assert "Nacht · 20:00–02:45 (+1)" in response.content.decode()
    assert window["enabled"]
    assert query_of(window["prev_url"]) == {**params, "date_from": "2026-10-23", "date_to": "2026-10-23"}
    assert query_of(window["off_url"]) == context_params
    whole_day = next(choice for choice in window["choices"] if not choice["value"])
    assert query_of(whole_day["url"]) == {key: value for key, value in params.items() if key != "time_filter"}
    filter_target = "event-table" if route == "event_list" else "activity-results"
    partial = client.get(url, params, headers={"HX-Request": "true", "HX-Target": filter_target})
    assert partial.context["day_window"]["off_url"] == window["off_url"]
    assert b'data-testid="list-day-window"' in partial.content
    for bad_id in (str(foreign.pk), "bogus"):
        other = client.get(url, {**params, "time_filter": bad_id})
        assert other.context["day_window"]["enabled"]
        assert not other.context["day_window"]["selected"]
        assert b"Fremde Schicht" not in other.content


@pytest.mark.parametrize("route", ["event_list", "activity_list"])
def test_day_window_includes_only_the_shift_start(
    client, staff_user, facility, doc_type_contact, client_identified, route
):
    day = date(2026, 10, 24)
    night = TimeFilter.objects.create(facility=facility, label="Nacht", start_time=time(20), end_time=time(2, 45))
    # UTC arithmetic: adding to a fold=1 wall time would land in the first 02:xx hour.
    start, end = (moment.astimezone(UTC) for moment in get_time_range(day, night))
    second = timedelta(seconds=1)
    moments = (start - second, start, end - timedelta(minutes=1), end, end + second)
    events = []
    activities = []
    for moment in moments:
        events.append(Event.objects.create(facility=facility, document_type=doc_type_contact, occurred_at=moment))
        activities.append(_activity(facility, staff_user, client_identified, moment))
    client.force_login(staff_user)
    response = client.get(
        reverse(f"core:{route}"), {"day_window": "1", "date_from": day, "date_to": day, "time_filter": night.pk}
    )
    assert response.status_code == 200
    if route == "event_list":
        assert {item.pk for item in response.context["events"]} == {item.pk for item in events[1:3]}
    else:
        assert {item.pk for item in response.context["page"]} == {item.pk for item in activities[1:3]}


@pytest.mark.parametrize("day", ["2026-06-22", "2026-10-24", "2026-10-25"], ids=["regular", "before", "change"])
@pytest.mark.parametrize("selection", ["night", "all"])
@pytest.mark.parametrize("route", ["event_list", "activity_list", "dashboard"])
def test_day_window_reads_the_shifts_once_on_a_clock_change(client, staff_user, facility, route, selection, day):
    windows = [
        TimeFilter.objects.create(facility=facility, label=f"{name} {minute}", start_time=start, end_time=end)
        for minute in range(10, 14)
        for name, start, end in (("Night", time(20), time(2, minute)), ("Early", time(2, minute), time(9)))
    ]
    inactive = TimeFilter.objects.create(
        facility=facility, label="Inactive", start_time=time(2, 12), end_time=time(9), is_active=False
    )
    PersonalDashboardLayout.objects.create(owner=staff_user, facility=facility, widgets=["day_window"])
    selected = str(windows[0].pk) if selection == "night" else ""
    if route == "dashboard":
        params = {"date": day, "time_filter": selected or "all"}
    else:
        params = {
            "day_window": "1",
            "date_from": day,
            "date_to": day,
            **({"time_filter": selected} if selected else {}),
        }
    client.force_login(staff_user)

    with CaptureQueriesContext(connection) as queries:
        controls = client.get(reverse(f"core:{route}"), params).context["day_window"]

    assert sum(TimeFilter._meta.db_table in query["sql"] for query in queries) == 1
    assert controls["selected"] == selected
    # The loaded shifts give the same times as a shift that reads the others itself.
    assert {choice["value"]: choice["label"] for choice in controls["choices"]} == {
        "": "Ganzer Tag",
        **{
            str(window.pk): f"{window.label} · {format_shift_window(*get_time_range(date.fromisoformat(day), window))}"
            for window in windows
        },
    }
    assert str(inactive.pk) not in {choice["value"] for choice in controls["choices"]}


@pytest.mark.parametrize("years", [1, 5])
@pytest.mark.parametrize("route", ["event_list", "activity_list"])
def test_a_shift_over_years_reads_the_shifts_once(
    client, staff_user, facility, doc_type_contact, client_identified, route, years
):
    """02:30 is skipped or repeated once a year, so the start depends on the other shifts each time (#3354)."""
    TimeFilter.objects.create(facility=facility, label="Night", start_time=time(20), end_time=time(2, 30))
    early = TimeFilter.objects.create(facility=facility, label="Early", start_time=time(2, 30), end_time=time(9))
    first, last = date(2026 - years, 6, 22), date(2026, 6, 22)
    shown = set()
    for day in (first, last):
        for hour in (1, 5):
            moment = get_time_range(day)[0] + timedelta(hours=hour)
            event = Event.objects.create(facility=facility, document_type=doc_type_contact, occurred_at=moment)
            activity = _activity(facility, staff_user, client_identified, moment)
            if hour == 5:
                shown.add(event.pk if route == "event_list" else activity.pk)
    client.force_login(staff_user)

    with CaptureQueriesContext(connection) as queries:
        response = client.get(
            reverse(f"core:{route}"),
            {"date_from": first.isoformat(), "date_to": last.isoformat(), "time_filter": str(early.pk)},
        )

    assert sum(TimeFilter._meta.db_table in query["sql"] for query in queries) == 1
    assert {row.pk for row in response.context["events" if route == "event_list" else "page"]} == shown


def _activity(facility, actor, target, moment):
    return Activity.objects.create(
        facility=facility,
        actor=actor,
        verb=Activity.Verb.UPDATED,
        target_type=ContentType.objects.get_for_model(target),
        target_id=target.pk,
        occurred_at=moment,
    )


def _ids_on(client, day, shift_param, *, records):
    """Return the ids each of the three views shows for *day* and the shift."""
    feed = client.get(reverse("core:zeitstrom"), {"date": day.isoformat(), "time_filter": shift_param})
    in_feed = {(entry["type"], entry["object"].pk) for entry in feed.context["feed_items"]}
    params = {"day_window": "1", "date_from": day.isoformat(), "date_to": day.isoformat()}
    if shift_param != "all":
        params["time_filter"] = shift_param
    events = {item.pk for item in client.get(reverse("core:event_list"), params).context["events"]}
    activities = {item.pk for item in client.get(reverse("core:activity_list"), params).context["page"]}
    return {
        name: {
            "zeitstrom_event": ("event", event.pk) in in_feed,
            "zeitstrom_activity": ("activity", activity.pk) in in_feed,
            "event_list": event.pk in events,
            "activity_list": activity.pk in activities,
        }
        for name, (event, activity) in records.items()
    }


@pytest.mark.parametrize("shift_window", [(time(22), time(8)), None], ids=["night", "whole_day"])
def test_day_window_lists_match_the_zeitstrom_at_the_window_end(
    client, staff_user, facility, doc_type_contact, client_identified, shift_window
):
    day = date(2026, 11, 20)
    shift = None
    if shift_window is not None:
        shift = TimeFilter.objects.create(
            facility=facility, label="Nacht", start_time=shift_window[0], end_time=shift_window[1]
        )
    end = get_time_range(day, shift)[1].astimezone(UTC)
    if shift is None:
        # The whole day ends at 23:59:59.999999; the next midnight is the first moment after it.
        moments = {"last": end, "after": end + timedelta(microseconds=1)}
    else:
        moments = {"last": end - timedelta(microseconds=1), "after": end}
    records = {
        name: (
            Event.objects.create(facility=facility, document_type=doc_type_contact, occurred_at=moment),
            _activity(facility, staff_user, client_identified, moment),
        )
        for name, moment in moments.items()
    }
    client.force_login(staff_user)
    shift_param = str(shift.pk) if shift else "all"

    seen = _ids_on(client, day, shift_param, records=records)

    assert seen["last"] == dict.fromkeys(seen["last"], True)
    assert seen["after"] == dict.fromkeys(seen["after"], False)
    if shift is None:
        assert timezone.localtime(moments["after"]).time() == time(0)
        next_day = _ids_on(client, day + timedelta(days=1), "all", records={"after": records["after"]})
        assert next_day["after"] == dict.fromkeys(next_day["after"], True)


def test_whole_day_remains_available_without_shifts(client, staff_user, facility, doc_type_contact):
    day = date(2026, 3, 29)
    start, last_moment = get_time_range(day)
    included = Event.objects.create(facility=facility, document_type=doc_type_contact, occurred_at=last_moment)
    Event.objects.create(
        facility=facility, document_type=doc_type_contact, occurred_at=start - timedelta(microseconds=1)
    )
    Event.objects.create(
        facility=facility, document_type=doc_type_contact, occurred_at=last_moment + timedelta(microseconds=1)
    )
    staff_user.preferred_language = "en"
    staff_user.save(update_fields=["preferred_language"])
    client.force_login(staff_user)
    response = client.get(reverse("core:event_list"), {"day_window": "1", "date_from": day, "date_to": day})
    assert b"All day" in response.content
    assert [item.pk for item in response.context["events"]] == [included.pk]
    assert len(response.context["day_window"]["choices"]) == 1


def test_dashboard_day_window_widget_preserves_saved_order_and_opens_each_destination(client, staff_user, facility):
    night = TimeFilter.objects.create(facility=facility, label="Nacht", start_time=time(22), end_time=time(8))
    preference = PersonalDashboardLayout.objects.create(owner=staff_user, facility=facility, widgets=["tally", "feed"])
    client.force_login(staff_user)
    layout_url = reverse("core:dashboard_layout")
    editor = client.get(layout_url)
    assert next(row for row in editor.context["rows"] if row["key"] == "day_window")["visible"] is False
    ordered = ["tally", "day_window", "feed"]
    for _ in range(2):
        editor = client.get(layout_url)
        response = client.post(
            layout_url,
            {
                "order": ordered + [row["key"] for row in editor.context["rows"] if row["key"] not in ordered],
                "visible": ordered,
                "revision": editor.context["layout_revision"],
                "operation": "save",
            },
        )
        assert response.status_code == 302
        preference.refresh_from_db()
        assert preference.widgets == ordered

    day = "2026-10-24"
    response = client.get(reverse("core:dashboard"), {"date": day, "time_filter": night.pk})
    assert 'data-dashboard-widget="day_window"' in response.content.decode()
    # The day and shift links stay on /start/: at / the same keys are a
    # retired Zeitstrom filter form and answer 404 (Refs #2991, #3232).
    controls = response.context["day_window"]
    own_links = [controls["prev_url"], controls["next_url"], *(choice["url"] for choice in controls["choices"])]
    assert {urlsplit(url).path for url in own_links} == {reverse("core:dashboard")}
    links = controls["destinations"]
    assert len(links) == 3
    queries = {link["key"]: query_of(link["url"]) for link in links}
    assert queries["zeitstrom"] == {"date": day, "time_filter": str(night.pk)}
    assert (
        queries["events"]
        == queries["activities"]
        == {
            "day_window": "1",
            "date_from": day,
            "date_to": day,
            "time_filter": str(night.pk),
        }
    )


def _show_day_window(user, facility, widgets):
    PersonalDashboardLayout.objects.update_or_create(owner=user, facility=facility, defaults={"widgets": widgets})


def _dashboard_queries(client, url, params):
    client.get(url, params)
    with CaptureQueriesContext(connection) as queries:
        response = client.get(url, params)
    assert response.status_code == 200
    return response, len(queries)


def test_lead_work_centre_renders_the_day_window_with_one_extra_query(client, lead_user, facility):
    night = TimeFilter.objects.create(facility=facility, label="Nacht", start_time=time(22), end_time=time(8))
    client.force_login(lead_user)
    url = reverse("core:dashboard")
    params = {"date": "2026-10-24", "time_filter": str(night.pk)}

    _show_day_window(lead_user, facility, ["statistics"])
    hidden, without_widget = _dashboard_queries(client, url, params)
    assert hidden.templates[0].name == "core/dashboard/role_lead.html"
    assert b'data-dashboard-widget="day_window"' not in hidden.content
    assert "day_window" not in hidden.context

    _show_day_window(lead_user, facility, ["statistics", "day_window"])
    shown, one_shift = _dashboard_queries(client, url, params)
    html = shown.content.decode()
    assert 'data-dashboard-widget="day_window"' in html
    assert "Nacht · 22:00–08:00 (+1)" in html
    assert [link["key"] for link in shown.context["day_window"]["destinations"]] == [
        "zeitstrom",
        "events",
        "activities",
    ]
    assert query_of(shown.context["day_window"]["destinations"][1]["url"])["time_filter"] == str(night.pk)
    assert one_shift == without_widget + 1

    for hour in range(1, 6):
        TimeFilter.objects.create(facility=facility, label=f"Schicht {hour}", start_time=time(hour), end_time=time(23))
    many, many_shifts = _dashboard_queries(client, url, params)
    assert len(many.context["day_window"]["choices"]) == 7
    assert many_shifts == one_shift


@pytest.mark.parametrize(("role_user", "sees_restricted"), [("assistant_user", False), ("admin_user", True)])
def test_day_window_destinations_keep_the_role_read_limits(
    request,
    client,
    facility,
    doc_type_contact,
    doc_type_crisis,
    client_identified,
    case_open,
    role_user,
    sees_restricted,
):
    user = request.getfixturevalue(role_user)
    day = date(2026, 11, 20)
    moment = get_time_range(day)[0] + timedelta(hours=10)
    normal = Event.objects.create(facility=facility, document_type=doc_type_contact, occurred_at=moment)
    elevated = Event.objects.create(facility=facility, document_type=doc_type_crisis, occurred_at=moment)
    person_activity = _activity(facility, user, client_identified, moment)
    case_activity = _activity(facility, user, case_open, moment)
    _show_day_window(user, facility, ["day_window"])
    client.force_login(user)

    dashboard = client.get(reverse("core:dashboard"), {"date": day.isoformat(), "time_filter": "all"})
    assert dashboard.status_code == 200
    assert 'data-dashboard-widget="day_window"' in dashboard.content.decode()
    links = {link["key"]: link["url"] for link in dashboard.context["day_window"]["destinations"]}
    assert set(links) == {"zeitstrom", "events", "activities"}
    for url in links.values():
        assert client.get(url).status_code == 200

    events = {item.pk for item in client.get(links["events"]).context["events"]}
    activities = {item.pk for item in client.get(links["activities"]).context["page"]}
    assert events == ({normal.pk, elevated.pk} if sees_restricted else {normal.pk})
    assert activities == ({person_activity.pk, case_activity.pk} if sees_restricted else {person_activity.pk})


@pytest.mark.parametrize(
    ("day", "start_time", "end_time", "utc_start", "utc_end"),
    [
        # Spring forward: 02:00-03:00 does not exist, the night keeps its 6 h 45 duration.
        (date(2026, 3, 28), time(20), time(2, 45), "2026-03-28T19:00", "2026-03-29T01:45"),
        (date(2026, 3, 29), time(1), time(4), "2026-03-29T00:00", "2026-03-29T02:00"),
        # Fall back: the window ends on the second 02:45, both 02:xx hours belong to the night.
        (date(2026, 10, 24), time(20), time(2, 45), "2026-10-24T18:00", "2026-10-25T01:45"),
        (date(2026, 10, 25), time(1), time(4), "2026-10-24T23:00", "2026-10-25T03:00"),
    ],
    ids=["march-night", "march-sunday", "october-night", "october-sunday"],
)
def test_day_window_shift_on_dst_change_uses_the_feed_instants(
    client, staff_user, facility, doc_type_contact, day, start_time, end_time, utc_start, utc_end
):
    shift = TimeFilter.objects.create(facility=facility, label="Schicht", start_time=start_time, end_time=end_time)
    start = datetime.fromisoformat(utc_start).replace(tzinfo=UTC)
    end = datetime.fromisoformat(utc_end).replace(tzinfo=UTC)
    second = timedelta(seconds=1)
    inside = [start, end - timedelta(minutes=30), end - timedelta(microseconds=1)]
    outside = [start - second, end, end + second]
    created = {
        moment: Event.objects.create(facility=facility, document_type=doc_type_contact, occurred_at=moment)
        for moment in inside + outside
    }
    client.force_login(staff_user)

    response = client.get(
        reverse("core:event_list"),
        {"day_window": "1", "date_from": day.isoformat(), "date_to": day.isoformat(), "time_filter": shift.pk},
    )

    assert {item.pk for item in response.context["events"]} == {created[moment].pk for moment in inside}


@pytest.mark.parametrize("kind", ["events", "activities"])
def test_saved_filter_keeps_the_day_window_for_one_day(facility, staff_user, kind):
    night = TimeFilter.objects.create(facility=facility, label="Nacht", start_time=time(22), end_time=time(8))
    params = {"day_window": "1", "date_from": "2026-10-24", "date_to": "2026-10-24", "time_filter": str(night.pk)}

    definition = make_definition(kind, params, facility, staff_user)
    state, valid = restore_definition(definition, kind, facility, staff_user, today=date(2026, 11, 29))

    assert valid
    assert {key: state[key] for key in params} == params


def test_saved_filter_drops_or_rejects_the_day_window_for_a_period(facility, staff_user):
    params = {"day_window": "1", "date_from": "2026-10-24", "date_to": "2026-10-25"}

    events = make_definition("events", params, facility, staff_user)
    state, valid = restore_definition(events, "events", facility, staff_user, today=date(2026, 11, 29))
    assert valid
    assert "day_window" not in state
    assert (state["date_from"], state["date_to"]) == ("2026-10-24", "2026-10-25")

    with pytest.raises(ValidationError, match="Bedingungen: Tag und Schicht. Es wurde nichts"):
        make_definition("activities", params, facility, staff_user)
    stored = {"version": 1, "params": params, "fields": []}
    state, valid = restore_definition(stored, "activities", facility, staff_user)
    assert not valid
    assert "day_window" not in state
