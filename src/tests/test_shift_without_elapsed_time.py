"""A shift that falls into the skipped spring hour holds no time that day (#3353).

02:45-03:15 starts at a clock time that does not exist on 29 March 2026 in
Europe/Berlin. The start moves to 03:45 summer time, past the end at 03:15.
Such a shift drops out for that day: it owns no contact, no page fails on it,
its times never run backwards, and the note deadlines follow the next shift
that holds time. The night shift before it is covered in
test_shift_clock_change_overlap.py.
"""

from datetime import UTC, date, datetime, time, timedelta
from unittest.mock import patch

import pytest
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.urls import reverse

from core.models import Activity, Event, TimeFilter
from core.services.case.handover import build_handover_summary
from core.services.case.handover_note import Shift, next_shift, save_note
from core.services.events import build_feed_items, get_time_range
from core.services.events.list_filters import filter_occurrence_window
from core.services.zeitstrom_display import format_shift_window
from core.services.zeitstrom_watch import build_zeitstrom_page_scope

pytestmark = pytest.mark.django_db

TICK = timedelta(microseconds=1)
SPRING = date(2026, 3, 29)  # Berlin skips 02:00-02:59
DAY_BEFORE, DAY_AFTER = SPRING - timedelta(days=1), SPRING + timedelta(days=1)
# Day and the contacts that 02:45-03:15 owns on it.
DAYS = [
    pytest.param(DAY_BEFORE, 1, id="day-before"),
    pytest.param(SPRING, 0, id="change-day"),
    pytest.param(DAY_AFTER, 1, id="day-after"),
]

NIGHT = (time(20), time(2, 45))
BRIDGE = (time(2, 45), time(3, 15))
MORNING = (time(3, 15), time(9))


def _shift(facility, bounds, order=0, **kwargs):
    return TimeFilter.objects.create(
        facility=facility,
        label=f"{bounds[0]:%H:%M}",
        start_time=bounds[0],
        end_time=bounds[1],
        sort_order=order,
        **kwargs,
    )


def _utc(day, hour, minute=0):
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=UTC)


@pytest.fixture
def bridge(facility):
    return _shift(facility, BRIDGE, 2)


@pytest.fixture
def records(facility, staff_user, doc_type_contact, client_identified):
    """One contact and one activity at 01:20 UTC on the change day, at 02:00 UTC on both days around it."""
    target_type = ContentType.objects.get_for_model(client_identified)
    moments = {DAY_BEFORE: _utc(DAY_BEFORE, 2), SPRING: _utc(SPRING, 1, 20), DAY_AFTER: _utc(DAY_AFTER, 1)}
    contacts, activities = {}, {}
    for day, moment in moments.items():
        contacts[day] = Event.objects.create(facility=facility, document_type=doc_type_contact, occurred_at=moment).pk
        activities[day] = Activity.objects.create(
            facility=facility,
            actor=staff_user,
            verb=Activity.Verb.UPDATED,
            occurred_at=moment,
            target_type=target_type,
            target_id=client_identified.pk,
        ).pk
    return {"contacts": contacts, "activities": activities}


# The shift filter of the lists.


def test_period_filter_skips_the_day_on_which_the_shift_drops_out(facility, bridge, records):
    events = Event.objects.for_facility(facility)
    contacts = records["contacts"]

    period = filter_occurrence_window(events, DAY_BEFORE, DAY_AFTER, bridge)
    assert set(period.values_list("pk", flat=True)) == {contacts[DAY_BEFORE], contacts[DAY_AFTER]}
    for day_window in (True, False):
        single = filter_occurrence_window(events, SPRING, SPRING, bridge, day_window=day_window)
        assert not single.exists(), day_window


@pytest.mark.parametrize(
    ("route", "kind", "rows"),
    [("core:event_list", "contacts", "events"), ("core:activity_list", "activities", "page")],
    ids=["events", "activities"],
)
@pytest.mark.parametrize("period", ["around", "change-day"])
def test_lists_answer_for_a_period_with_a_dropped_shift(client, staff_user, bridge, records, route, kind, rows, period):
    first, last = (DAY_BEFORE, DAY_AFTER) if period == "around" else (SPRING, SPRING)
    client.force_login(staff_user)
    client.raise_request_exception = False

    response = client.get(
        reverse(route),
        {"date_from": first.isoformat(), "date_to": last.isoformat(), "time_filter": str(bridge.pk)},
    )

    assert response.status_code == 200
    expected = {records[kind][DAY_BEFORE], records[kind][DAY_AFTER]} if period == "around" else set()
    assert {item.pk for item in response.context[rows]} == expected


# The day arrows keep the chosen shift, so the change day is one click away from both days around it.
@pytest.mark.parametrize(("day", "contacts"), DAYS)
def test_timeline_opens_around_a_dropped_shift(client, staff_user, bridge, records, day, contacts):
    client.force_login(staff_user)
    client.raise_request_exception = False

    response = client.get(reverse("core:zeitstrom"), {"date": day.isoformat(), "time_filter": str(bridge.pk)})

    assert response.status_code == 200
    assert response.context["selected_filter"] == bridge
    assert response.context["kpis"]["contacts_count"] == contacts


@pytest.mark.parametrize("part", ["zeitstrom_feed_partial", "zeitstrom_kpi_partial", "zeitstrom_watch"])
@pytest.mark.parametrize(("day", "contacts"), DAYS)
def test_timeline_updates_answer_around_a_dropped_shift(
    client, facility, staff_user, bridge, records, day, contacts, part
):
    client.force_login(staff_user)
    client.raise_request_exception = False

    response = client.get(
        reverse(f"core:{part}"),
        {"date": day.isoformat(), "time_filter": str(bridge.pk)},
        headers={"X-Zeitstrom-Page-Scope": build_zeitstrom_page_scope(staff_user, facility)},
    )

    assert response.status_code == 200
    if part == "zeitstrom_kpi_partial":
        assert response.context["kpis"]["contacts_count"] == contacts


# Bounds and shown times.


@pytest.mark.parametrize(
    ("start", "end", "collapse", "shown"),
    [(time(2, 45), time(3, 15), (1, 15), "03:15"), (time(2, 30), time(3), (1, 0), "03:00")],
    ids=["past-the-gap", "end-of-the-gap"],
)
def test_bounds_of_a_dropped_shift_never_run_backwards(facility, staff_user, start, end, collapse, shown):
    window = _shift(facility, (start, end))

    for windows in (None, [window]):
        bounds = get_time_range(SPRING, window, time_filters=windows)
        assert [moment.astimezone(UTC) for moment in bounds] == [_utc(SPRING, *collapse)] * 2
    assert format_shift_window(*get_time_range(SPRING, window)) == f"{shown}–{shown}"
    summary = build_handover_summary(facility, SPRING, window, staff_user)
    assert summary["shift_range"] == f"{shown} – {shown}"


# Note deadlines.


@pytest.mark.parametrize("other", [None, "without-duration", "inactive"])
@pytest.mark.parametrize(
    ("bounds", "deadline"),
    [(BRIDGE, _utc(DAY_AFTER, 1, 15)), ((time(2, 30), time(3, 30)), _utc(DAY_AFTER, 1, 30))],
    ids=["backwards", "one-instant"],
)
def test_deadline_of_the_day_before_reaches_the_next_shift_that_holds_time(
    facility, staff_user, bounds, deadline, other
):
    only = _shift(facility, bounds, 1)
    if other == "without-duration":
        _shift(facility, (time(12), time(12)), 0)
    elif other == "inactive":
        _shift(facility, (time(8), time(16)), 0, is_active=False)
    shift = Shift(DAY_BEFORE, only)

    assert next_shift(facility, shift) == Shift(DAY_AFTER, only)
    note = save_note(facility, shift, staff_user, "First", now=_utc(DAY_BEFORE, 2))
    note.refresh_from_db()
    assert note.editable_until.astimezone(UTC) == deadline

    assert save_note(facility, shift, staff_user, "Second", now=deadline - TICK) is not None
    with pytest.raises(ValidationError):
        save_note(facility, shift, staff_user, "Third", now=deadline)


# Roster with the dropped shift first, position of the shift that takes over and the end of that shift.
TAKEN_OVER = {
    "starts-there": ([BRIDGE, NIGHT, MORNING], 2, _utc(SPRING, 7)),
    "overlaps-on-the-clock": ([BRIDGE, NIGHT, (time(3), time(9)), (time(9), time(20))], 2, _utc(SPRING, 7)),
    "after-another-dropped-shift": (
        [(time(2, 30), time(2, 45)), (time(20), time(2, 30)), BRIDGE, MORNING],
        3,
        _utc(SPRING, 7),
    ),
    # 02:05-02:35 moves to 03:05 and still runs at 03:10, but it comes first on the clock.
    "after-a-shift-that-moved": (
        [(time(2, 40), time(3, 10)), (time(2, 5), time(2, 35)), (time(3, 30), time(9))],
        2,
        _utc(SPRING, 7),
    ),
    # 03:05-03:10 is over at 03:15, so it cannot be the shift that reads the note.
    "over-by-then": ([BRIDGE, (time(3, 5), time(3, 10)), (time(9), time(12))], 2, _utc(SPRING, 10)),
}


@pytest.mark.parametrize("case", TAKEN_OVER)
def test_note_of_a_dropped_shift_is_handed_to_the_next_shift_that_holds_time(facility, staff_user, case):
    roster, position, deadline = TAKEN_OVER[case]
    windows = [_shift(facility, bounds, order) for order, bounds in enumerate(roster)]
    dropped = Shift(SPRING, windows[0])

    assert next_shift(facility, dropped) == Shift(SPRING, windows[position])
    assert next_shift(facility, dropped, time_filters=windows[::-1]) == Shift(SPRING, windows[position])
    note = save_note(facility, dropped, staff_user, "Explicit choice", now=deadline - TICK)
    note.refresh_from_db()
    assert (note.shift_date, note.time_filter) == (SPRING, windows[0])
    assert note.window_start == note.window_end < note.editable_until == deadline


def test_a_shift_starting_with_a_window_without_a_duration_takes_its_note(facility):
    empty = Shift(DAY_BEFORE, _shift(facility, (time(12), time(12)), 0))
    morning = _shift(facility, (time(6), time(12)), 1)
    afternoon = _shift(facility, (time(12), time(18)), 2)

    assert next_shift(facility, empty) == Shift(DAY_BEFORE, afternoon)
    # A shift with a duration is never followed by one that starts with it.
    assert next_shift(facility, Shift(DAY_BEFORE, afternoon)) == Shift(SPRING, morning)


@pytest.mark.parametrize(
    "day",
    [date(2026, 6, 22), SPRING - timedelta(days=3), date(2026, 10, 22)],
    ids=["regular-day", "three-days-before-spring", "three-days-before-autumn"],
)
def test_next_shift_reads_the_shifts_once(facility, django_assert_num_queries, bridge, day):
    night, morning = _shift(facility, NIGHT, 1), _shift(facility, MORNING, 3)
    # The night two days later ends in the skipped or repeated hour and would read the shifts again.
    for windows, queries in ((None, 1), ([night, bridge, morning], 0)):
        with django_assert_num_queries(queries):
            assert next_shift(facility, Shift(day, night), time_filters=windows) == Shift(
                day + timedelta(days=1), bridge
            )


# Day, roster, position of the shift that gives way and the start and end of the shift that takes over.
GIVES_WAY = {
    # 02:25-02:50 would run from 03:25 to 03:50, but the next shift on the clock starts at 03:05.
    "spring": (
        SPRING,
        [(time(2, 25), time(2, 50)), (time(3, 5), time(3, 15))],
        0,
        _utc(SPRING, 1, 5),
        _utc(SPRING, 1, 15),
    ),
    # 02:00-02:05 would start at the second 02:00, but the next shift starts at the first 02:10.
    "autumn": (
        date(2026, 10, 25),
        [(time(22), time(2)), (time(2), time(2, 5)), (time(2, 10), time(2, 20)), (time(2, 30), time(22))],
        1,
        datetime(2026, 10, 25, 0, 10, tzinfo=UTC),
        datetime(2026, 10, 25, 0, 30, tzinfo=UTC),
    ),
}


@pytest.mark.parametrize("case", GIVES_WAY)
def test_a_shift_that_gives_way_drops_out_where_the_next_one_starts(facility, staff_user, doc_type_contact, case):
    day, roster, position, change, deadline = GIVES_WAY[case]
    windows = [_shift(facility, bounds, order) for order, bounds in enumerate(roster)]
    dropped, following = (Shift(day, windows[position + step]) for step in (0, 1))
    contact = Event.objects.create(facility=facility, document_type=doc_type_contact, occurred_at=change)

    for loaded in (None, windows, windows[::-1]):
        bounds = get_time_range(day, dropped.time_filter, time_filters=loaded)
        assert [moment.astimezone(UTC) for moment in bounds] == [change] * 2
    assert build_feed_items(facility, day, "events", dropped.time_filter, staff_user) == []
    feed = build_feed_items(facility, day, "events", following.time_filter, staff_user)
    assert [item["object"].pk for item in feed] == [contact.pk]

    assert next_shift(facility, dropped) == following
    note = save_note(facility, dropped, staff_user, "Explicit choice", now=change)
    note.refresh_from_db()
    assert (note.window_start, note.window_end, note.editable_until) == (change, change, deadline)


# Controls that already hold and must keep holding.


def test_stored_note_of_a_dropped_shift_stays_readable(client, facility, staff_user, bridge):
    _shift(facility, NIGHT, 1)
    _shift(facility, MORNING, 3)
    save_note(facility, Shift(SPRING, bridge), staff_user, "Stored message", now=_utc(SPRING, 2))
    client.force_login(staff_user)

    with patch("django.utils.timezone.now", return_value=_utc(SPRING, 12)):
        page = client.get(reverse("core:handover"), {"date": SPRING.isoformat(), "time_filter": str(bridge.pk)})

    assert page.status_code == 200
    assert page.context["handover_note_display"] == Shift(SPRING, bridge)
    assert "Stored message" in page.content.decode()


def test_shift_filter_accepts_a_window_without_a_duration(facility, doc_type_contact):
    empty = _shift(facility, (time(9), time(9)))
    Event.objects.create(facility=facility, document_type=doc_type_contact, occurred_at=_utc(date(2026, 6, 22), 7))
    events = Event.objects.for_facility(facility)
    assert not filter_occurrence_window(events, date(2026, 6, 21), date(2026, 6, 23), empty).exists()
