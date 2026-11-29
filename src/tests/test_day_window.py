from datetime import date, time, timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from django.contrib.contenttypes.models import ContentType
from django.urls import reverse

from core.models import Activity, Event, PersonalDashboardLayout, TimeFilter
from core.services.events.feed import get_time_range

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
def test_day_window_keeps_the_shift_start_and_excludes_the_end(
    client, staff_user, facility, doc_type_contact, client_identified, route
):
    day = date(2026, 10, 24)
    night = TimeFilter.objects.create(facility=facility, label="Nacht", start_time=time(20), end_time=time(2, 45))
    start, end = get_time_range(day, night)
    events = []
    activities = []
    for moment in (start, end - timedelta(minutes=1), end):
        events.append(Event.objects.create(facility=facility, document_type=doc_type_contact, occurred_at=moment))
        activity = Activity.objects.create(
            facility=facility,
            actor=staff_user,
            verb=Activity.Verb.CREATED,
            target_type=ContentType.objects.get_for_model(client_identified),
            target_id=client_identified.pk,
        )
        Activity.objects.filter(pk=activity.pk).update(occurred_at=moment)
        activities.append(activity)
    client.force_login(staff_user)
    response = client.get(
        reverse(f"core:{route}"), {"day_window": "1", "date_from": day, "date_to": day, "time_filter": night.pk}
    )
    assert response.status_code == 200
    if route == "event_list":
        assert {item.pk for item in response.context["events"]} == {item.pk for item in events[:2]}
    else:
        assert {item.pk for item in response.context["page"]} == {item.pk for item in activities[:2]}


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
    links = response.context["day_window"]["destinations"]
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
