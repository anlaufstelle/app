"""One owner per boundary in consecutive shifts, including the two clock changes."""

import csv
import re
from collections import Counter
from datetime import UTC, date, datetime, time, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.urls import reverse

from core.models import Activity, Client, DocumentType, Event, TimeFilter, WorkItem
from core.services.case.handover import build_handover_summary
from core.services.case.handover_note import (
    Shift,
    compute_shift_window,
    current_shift,
    decrypt_note,
    get_note,
    is_shift_editable,
    next_shift,
    save_note,
)
from core.services.events import build_feed_items, build_tally_summary, current_tally_context, get_time_range
from core.services.events.list_filters import filter_occurrence_window
from core.services.system.export import export_events_csv
from core.services.zeitstrom_filters import resolve_zeitstrom_state
from core.services.zeitstrom_watch import _feed_projection

pytestmark = pytest.mark.django_db

BERLIN = ZoneInfo("Europe/Berlin")
DAY = date(2026, 6, 22)
TICK = timedelta(microseconds=1)


def _shift(facility, start, end, **kwargs):
    return TimeFilter.objects.create(facility=facility, label=str(start), start_time=start, end_time=end, **kwargs)


# The running shift is the first match in sort order: only with the outgoing
# shift first does a closed end show up at the boundary.
@pytest.mark.parametrize("outgoing_first", [True, False], ids=["outgoing-first", "incoming-first"])
@pytest.mark.parametrize(
    ("start", "change", "end", "boundary"),
    [
        (time(22), time(8), time(16), datetime(2026, 6, 22, 6, tzinfo=UTC)),
        (time(8), time(16), time(22), datetime(2026, 6, 22, 14, tzinfo=UTC)),
        (time(16), time(22), time(8), datetime(2026, 6, 22, 20, tzinfo=UTC)),
        (time(22), time(0), time(8), datetime(2026, 6, 21, 22, tzinfo=UTC)),
        (time(20), time(2, 45), time(9), datetime(2026, 3, 29, 1, 45, tzinfo=UTC)),
        (time(20), time(2, 45), time(9), datetime(2026, 10, 25, 1, 45, tzinfo=UTC)),
    ],
    ids=["08", "16", "22", "midnight", "spring-gap", "autumn-second-hour"],
)
def test_consecutive_shifts_share_one_instant(
    facility, staff_user, doc_type_contact, start, change, end, boundary, outgoing_first
):
    outgoing = _shift(facility, start, change, sort_order=1 if outgoing_first else 2)
    incoming = _shift(facility, change, end, sort_order=2 if outgoing_first else 1)
    day = boundary.astimezone(BERLIN).date()
    previous = day - timedelta(days=1) if start > change else day
    before, after = Shift(previous, outgoing), Shift(day, incoming)
    records = [
        Event.objects.create(facility=facility, document_type=doc_type_contact, occurred_at=moment)
        for moment in (boundary - TICK, boundary, boundary + TICK)
    ]

    assert get_time_range(previous, outgoing)[1].astimezone(UTC) == boundary
    assert get_time_range(day, incoming)[0].isoformat() == boundary.astimezone(BERLIN).isoformat()
    assert current_shift(facility, now=boundary - TICK) == before
    assert current_shift(facility, now=boundary) == after
    assert current_shift(facility, now=boundary + TICK) == after
    handover = resolve_zeitstrom_state({"view": "uebergabe"}, facility, today=day, now=boundary)
    assert Shift(handover.target_date, handover.time_filter) == before
    assert handover.live_context.time_filter == incoming

    for shift, expected in ((before, records[:1]), (after, records[1:])):
        shift_day, window = shift.shift_date, shift.time_filter
        feed = build_feed_items(facility, shift_day, "events", window, staff_user)
        assert {item["object"].pk for item in feed} == {item.pk for item in expected}
        for day_window in (True, False):
            queryset = filter_occurrence_window(
                Event.objects.for_facility(facility), shift_day, shift_day, window, day_window=day_window
            )
            assert set(queryset) == set(expected)


def test_repeated_hour_only_moves_a_shared_start_and_preserves_a_saved_note(facility, other_facility, staff_user):
    day = date(2026, 10, 25)
    start = time(2, 45)
    incoming = _shift(facility, start, time(9))
    _shift(other_facility, time(22), start)
    outgoing = _shift(facility, time(20), start, is_active=False)
    shift = Shift(day, incoming)
    first = datetime(2026, 10, 25, 0, 45, tzinfo=UTC)
    second = first + timedelta(hours=1)

    assert get_time_range(day, incoming)[0].astimezone(UTC) == first
    note = save_note(facility, shift, staff_user, "Morning", now=first)
    deadline = note.editable_until
    outgoing.is_active = True
    outgoing.save(update_fields=["is_active"])
    assert get_time_range(day, incoming)[0].astimezone(UTC) == second
    assert current_shift(facility, now=first) == Shift(day - timedelta(days=1), outgoing)
    assert current_shift(facility, now=second) == shift
    note.refresh_from_db()
    assert note.window_start == first
    assert note.editable_until == deadline
    assert is_shift_editable(facility, shift, now=deadline - TICK)
    assert not is_shift_editable(facility, shift, now=deadline)


def test_feed_watch_tally_and_handover_assign_all_cards_to_the_starting_shift(facility, staff_user, client_identified):
    morning = _shift(facility, time(8), time(16))
    late = _shift(facility, time(16), time(22))
    boundary = datetime(2026, 6, 22, 16, tzinfo=BERLIN)
    contact = DocumentType.objects.create(facility=facility, name="Contact", tally_enabled=True)
    ban = DocumentType.objects.create(
        facility=facility, name="Ban", system_type=DocumentType.SystemType.BAN, min_contact_stage="identified"
    )
    Event.objects.create(
        facility=facility,
        document_type=contact,
        occurred_at=boundary,
        is_anonymous=True,
        created_via=Event.CreatedVia.TALLY,
    )
    Event.objects.create(facility=facility, document_type=contact, occurred_at=boundary)
    Event.objects.create(facility=facility, document_type=ban, client=client_identified, occurred_at=boundary)
    Activity.objects.create(
        facility=facility,
        actor=staff_user,
        verb=Activity.Verb.UPDATED,
        occurred_at=boundary,
        target_type=ContentType.objects.get_for_model(client_identified),
        target_id=client_identified.pk,
    )
    task = WorkItem.objects.create(
        facility=facility,
        created_by=staff_user,
        item_type=WorkItem.ItemType.TASK,
        title="Task",
        priority="urgent",
        status="done",
    )
    WorkItem.objects.filter(pk=task.pk).update(created_at=boundary, updated_at=boundary)
    Client.objects.filter(pk=client_identified.pk).update(created_at=boundary)

    for shift, now, count in ((morning, boundary - TICK, 0), (late, boundary, 1)):
        state = resolve_zeitstrom_state({}, facility, today=DAY, now=now)
        assert state.time_filter == shift
        expected = Counter(["event", "tally_group", "ban", "activity", "workitem"] * count)
        feed = build_feed_items(facility, DAY, "all", shift, staff_user)
        assert Counter(item["type"] for item in feed) == expected
        assert Counter(kind for kind, _ in _feed_projection(facility, staff_user, state)) == expected
        summary = build_tally_summary(facility, staff_user, context=state.live_context)
        assert summary["tally_total"] == count
        assert [row["count"] for row in summary["rows"]] == [count]
        handover = build_handover_summary(facility, DAY, shift, staff_user)
        assert handover["stats"]["events_total"] == 3 * count
        for key in ("workitems_new", "workitems_completed", "clients_new", "bans_new"):
            assert handover["stats"][key] == count
        assert Counter(item["type"] for item in handover["highlights"]) == Counter(["ban", "task"] * count)


def test_calendar_export_and_tally_keep_the_last_microsecond(facility, admin_user, doc_type_contact):
    for start, end in ((8, 16), (16, 22), (22, 8)):
        _shift(facility, time(start), time(end))
    last = datetime.combine(DAY, time.max, BERLIN)
    boundaries = [datetime.combine(DAY, time(hour), BERLIN) for hour in (8, 16, 22)]
    for moment in [*boundaries, last, last + TICK]:
        Event.objects.create(
            facility=facility,
            document_type=doc_type_contact,
            occurred_at=moment,
            created_via=Event.CreatedVia.TALLY,
            is_anonymous=True,
        )
    rows = list(csv.reader(export_events_csv(facility, DAY, DAY, user=admin_user)))
    assert [row[:2] for row in rows[2:]] == [["22.06.2026", t] for t in ("23:59", "22:00", "16:00", "08:00")]
    context = current_tally_context(facility, time_filters=(), now=last)
    assert build_tally_summary(facility, admin_user, context=context)["tally_total"] == 4
    assert build_handover_summary(facility, DAY, None, admin_user)["stats"]["events_total"] == 4


def test_wall_clock_helper_excludes_both_day_and_night_ends():
    for start, end in ((time(8), time(16)), (time(16), time(22)), (time(22), time(8))):
        shift = TimeFilter(start_time=start, end_time=end)
        assert shift.covers_time(start)
        assert not shift.covers_time(end)


# Stored rows can contain windows without a duration.
@pytest.mark.parametrize("empty_count", [1, 2], ids=["one-empty", "two-empty"])
@pytest.mark.parametrize(
    "day",
    [date(2026, 10, 25), date(2026, 3, 29)],
    ids=["autumn-repeated-hour", "spring-skipped-hour"],
)
def test_empty_windows_neither_hold_time_nor_move_a_shared_start(
    facility, staff_user, doc_type_contact, empty_count, day
):
    empties = [
        TimeFilter.objects.create(
            facility=facility, label=f"Empty {index}", start_time=time(2, 45), end_time=time(2, 45), sort_order=index
        )
        for index in range(empty_count)
    ]
    regular = TimeFilter.objects.create(
        facility=facility, label="Regular", start_time=time(2, 45), end_time=time(9), sort_order=empty_count
    )
    # The first 02:45 in autumn; in spring 02:45 does not exist and maps to 03:45 summer time.
    start = datetime(2026, 10, 25, 0, 45, tzinfo=UTC) if day.month == 10 else datetime(2026, 3, 29, 1, 45, tzinfo=UTC)
    inside = start + timedelta(minutes=5)
    before = Event.objects.create(
        facility=facility, document_type=doc_type_contact, occurred_at=start - timedelta(minutes=5)
    )
    record = Event.objects.create(facility=facility, document_type=doc_type_contact, occurred_at=inside)
    active = list(TimeFilter.objects.for_facility(facility).filter(is_active=True).order_by("sort_order", "pk"))

    for window_list in (None, active):
        assert get_time_range(day, regular, time_filters=window_list)[0].astimezone(UTC) == start
        for empty in empties:
            empty_start, empty_end = get_time_range(day, empty, time_filters=window_list)
            assert empty_start == empty_end
            assert empty_start.astimezone(UTC) == empty_end.astimezone(UTC) == start
    assert current_shift(facility, now=inside) == Shift(day, regular)
    assert current_tally_context(facility, now=inside).time_filter == regular
    feed = build_feed_items(facility, day, "events", regular, staff_user)
    assert {item["object"].pk for item in feed} == {record.pk}
    assert before.pk not in {item["object"].pk for item in feed}


@pytest.mark.parametrize("empty_order", [0, 2], ids=["empty-first", "night-first"])
def test_empty_window_does_not_hide_the_night_shift_in_the_repeated_hour(facility, empty_order):
    day = date(2026, 10, 25)
    change = time(2, 45)
    night = _shift(facility, time(20), change, sort_order=1)
    TimeFilter.objects.create(
        facility=facility, label="Empty", start_time=change, end_time=change, sort_order=empty_order
    )
    morning = _shift(facility, change, time(9), sort_order=3)
    active = list(TimeFilter.objects.for_facility(facility).filter(is_active=True).order_by("sort_order", "pk"))
    boundary = datetime(2026, 10, 25, 1, 45, tzinfo=UTC)

    for windows in (None, active):
        assert get_time_range(day, morning, time_filters=windows)[0].astimezone(UTC) == boundary
    assert current_shift(facility, now=boundary - TICK) == Shift(day - timedelta(days=1), night)
    assert current_shift(facility, now=boundary) == Shift(day, morning)


def _handover_shift(client, staff_user, now, **params):
    with patch("django.utils.timezone.now", return_value=now):
        client.force_login(staff_user)
        response = client.get(reverse("core:handover"), {"view": "uebergabe", **params})
    assert response.status_code == 200
    return response.context["handover_note_display"]


@pytest.mark.parametrize("empty_order", [0, 3, None], ids=["empty-first", "empty-last", "no-empty"])
@pytest.mark.parametrize(
    ("moment", "previous_day"),
    [(time(0, 30), True), (time(0, 50), True), (time(1, 10), True), (time(1, 30), False), (time(2, 30), False)],
)
def test_autumn_handover_and_note_skip_empty_window(client, facility, staff_user, moment, previous_day, empty_order):
    day = date(2026, 10, 25)
    now = datetime.combine(day, moment, UTC)
    first = Shift(day, _shift(facility, time(1), time(2, 15), sort_order=1))
    regular = _shift(facility, time(2, 15), time(9), sort_order=2)
    if empty_order is not None:
        _shift(facility, time(2, 45), time(2, 45), sort_order=empty_order)

    expected = Shift(date(2026, 10, 24), regular) if previous_day else first
    assert _handover_shift(client, staff_user, now) == expected
    note = save_note(facility, first, staff_user, "Follow up", now=now)
    note.refresh_from_db()
    assert note.window_end == datetime(2026, 10, 25, 1, 15, tzinfo=UTC)
    assert note.editable_until == datetime(2026, 10, 25, 8, tzinfo=UTC)


@pytest.mark.parametrize("empty_order", [0, 3])
def test_midday_empty_window_does_not_end_the_morning_shift(client, facility, staff_user, empty_order):
    first = Shift(DAY, _shift(facility, time(8), time(16), sort_order=1))
    late = _shift(facility, time(16), time(22), sort_order=2)
    empty = _shift(facility, time(12), time(12), sort_order=empty_order)
    now = datetime(2026, 6, 22, 11, tzinfo=UTC)

    assert _handover_shift(client, staff_user, now) == Shift(DAY - timedelta(days=1), late)
    note = save_note(facility, first, staff_user, "Follow up", now=now)
    note.refresh_from_db()
    assert note.editable_until == datetime(2026, 6, 22, 20, tzinfo=UTC)

    assert current_shift(facility, now=now) == first
    chosen = _handover_shift(client, staff_user, now, time_filter=str(empty.pk))
    assert chosen == Shift(DAY, empty)
    saved = save_note(facility, chosen, staff_user, "Explicit choice", now=now)
    selected = get_note(facility, chosen)
    assert selected.pk == saved.pk
    assert selected.time_filter == empty
    assert decrypt_note(selected) == "Explicit choice"
    assert selected.editable_until == datetime(2026, 6, 22, 22, tzinfo=BERLIN)

    morning = get_note(facility, first)
    assert morning.pk == note.pk
    assert morning.time_filter == first.time_filter
    assert decrypt_note(morning) == "Follow up"
    assert morning.editable_until == note.editable_until
    assert morning.updated_at == note.updated_at


def test_only_empty_window_is_selectable_and_automatic(client, facility, staff_user):
    empty = _shift(facility, time(9), time(9))
    now = datetime(2026, 6, 22, 10, tzinfo=UTC)
    assert _handover_shift(client, staff_user, now, time_filter=str(empty.pk)) == Shift(DAY, empty)
    assert _handover_shift(client, staff_user, now) == Shift(DAY, empty)
    assert next_shift(facility, Shift(DAY, empty)) == Shift(DAY + timedelta(days=1), None)


# Expected: start of the window that ended last, and its day relative to DAY.
@pytest.mark.parametrize(
    ("empty_starts", "with_inactive_shift", "now", "expected_start", "expected_day"),
    [
        ([time(9)], False, datetime(2026, 6, 22, 6, 50, tzinfo=UTC), time(9), -1),
        ([time(9)], False, datetime(2026, 6, 22, 10, 50, tzinfo=UTC), time(9), 0),
        ([time(9), time(17)], False, datetime(2026, 6, 22, 6, 50, tzinfo=UTC), time(17), -1),
        ([time(9), time(17)], False, datetime(2026, 6, 22, 10, 50, tzinfo=UTC), time(9), 0),
        ([time(9), time(17)], False, datetime(2026, 6, 22, 15, 50, tzinfo=UTC), time(17), 0),
        ([time(9)], True, datetime(2026, 6, 22, 6, 50, tzinfo=UTC), time(9), -1),
        ([time(9)], True, datetime(2026, 6, 22, 14, 50, tzinfo=UTC), time(9), 0),
    ],
    ids=["one-before", "one-after", "two-before", "two-between", "two-after", "inactive-before", "inactive-after"],
)
def test_handover_page_keeps_the_last_note_when_every_active_window_is_empty(
    client, facility, staff_user, empty_starts, with_inactive_shift, now, expected_start, expected_day
):
    windows = {start: _shift(facility, start, start, sort_order=order) for order, start in enumerate(empty_starts, 1)}
    if with_inactive_shift:
        _shift(facility, time(8), time(16), sort_order=0, is_active=False)
    shift = Shift(DAY + timedelta(days=expected_day), windows[expected_start])
    save_note(facility, shift, staff_user, "Stored message", now=now)
    client.force_login(staff_user)

    with patch("django.utils.timezone.now", return_value=now):
        page = client.get(reverse("core:handover"))
        html = page.content.decode()
        assert page.context["handover_note_display"] == shift
        assert 'data-testid="handover-note-previous"' in html
        assert "Stored message" in html
        deadline = datetime.combine(shift.shift_date + timedelta(days=1), time.max, BERLIN)
        _save_note_from_page(client, page, facility, shift, "Updated message", deadline)
        reread = client.get(reverse("core:handover")).content.decode()
    assert "Updated message" in reread
    assert "Stored message" not in reread


def _save_note_from_page(client, page, facility, shift, text, deadline):
    html = page.content.decode()
    assert html.count('name="note"') == 1
    form = next(part for part in html.split("</form>") if 'name="note"' in part)
    fields = {
        "shift_date": shift.shift_date.isoformat(),
        "time_filter": str(shift.time_filter.pk),
        "display_date": shift.shift_date.isoformat(),
        "display_time_filter": str(shift.time_filter.pk),
    }
    for name, value in fields.items():
        assert f'<input type="hidden" name="{name}" value="{value}">' in form
    saved = client.post(reverse("core:handover_note"), {**fields, "note": text})
    assert saved.status_code == 200
    assert saved.context["handover_note_saved"]
    note = get_note(facility, shift)
    assert decrypt_note(note) == text
    assert note.shift_date == shift.shift_date
    assert note.time_filter == shift.time_filter
    assert note.editable_until == deadline


def _save_running_note(client, facility, staff_user, running, now, deadline):
    with patch("django.utils.timezone.now", return_value=now.astimezone(UTC)):
        client.force_login(staff_user)
        params = {"date": running.shift_date.isoformat(), "time_filter": running.time_filter_id}
        page = client.get(reverse("core:handover"), params)
        assert page.context["handover_note_display"] == running
        _save_note_from_page(client, page, facility, running, "Follow up", deadline)


@pytest.mark.parametrize(
    ("windows", "start_time", "moment", "deadline"),
    [
        (
            [(time(2, 45), time(3, 15)), (time(3, 15), time(3, 35)), (time(3, 35), time(3, 35))],
            time(3, 15),
            time(3, 25),
            datetime(2026, 3, 30, 1, 15, tzinfo=UTC),
        ),
        (
            [(time(2, 45), time(3, 15)), (time(3, 15), time(3, 35))],
            time(3, 15),
            time(3, 25),
            datetime(2026, 3, 30, 1, 15, tzinfo=UTC),
        ),
        (
            [(time(1), time(2, 30)), (time(2, 30), time(3)), (time(3), time(1))],
            time(3),
            time(3, 45),
            datetime(2026, 3, 30, 0, 30, tzinfo=UTC),
        ),
    ],
    ids=["with-empty", "without-empty", "night-shift"],
)
def test_note_stays_open_when_a_shift_starts_in_the_spring_gap(
    client, facility, staff_user, windows, start_time, moment, deadline
):
    day = date(2026, 3, 29)
    now = datetime.combine(day, moment, BERLIN)
    shifts = {start: _shift(facility, start, end, sort_order=i) for i, (start, end) in enumerate(windows)}
    running = Shift(day, shifts[start_time])
    assert current_shift(facility, now=now) == running
    window = compute_shift_window(facility, running)
    assert window.editable_until.astimezone(UTC) >= window.window_end.astimezone(UTC)

    _save_running_note(client, facility, staff_user, running, now, deadline)


@pytest.mark.parametrize(
    ("night_start", "shared_end", "end", "moment", "shared_keeps_time"),
    [(time(22), time(2, 15), time(22), time(12), False), (time(20), time(8), time(10), time(9), True)],
    ids=["gap", "overlap"],
)
def test_note_deadline_follows_shift_order_in_the_repeated_hour(
    client, facility, staff_user, night_start, shared_end, end, moment, shared_keeps_time
):
    day = date(2026, 10, 25)
    night = _shift(facility, night_start, time(2), sort_order=1)
    shared = _shift(facility, time(2), shared_end, sort_order=2)
    standalone = _shift(facility, time(2, 30), end, sort_order=3)
    running = Shift(day, standalone)
    now = datetime.combine(day, moment, BERLIN)
    deadline = datetime(2026, 10, 26, 1, tzinfo=UTC)
    assert current_shift(facility, now=now) == running

    _save_running_note(client, facility, staff_user, running, now, deadline)

    # The second 02:00 follows the first 02:30 in UTC, but precedes it on the roster.
    # With a break between the two, the standalone shift also takes the contested
    # time: the shared one keeps none and falls out on this day (#3339).
    previous = Shift(day - timedelta(days=1), night)
    after_night = Shift(day, shared) if shared_keeps_time else running
    for windows in (None, [night, shared, standalone], [standalone, shared, night]):
        assert next_shift(facility, previous, time_filters=windows) == after_night
        assert next_shift(facility, Shift(day, shared), time_filters=windows) == running
        assert next_shift(facility, running, time_filters=windows) == Shift(day, night)
        assert compute_shift_window(facility, running, time_filters=windows).editable_until == deadline


def test_next_shift_skips_a_window_that_collapses_to_one_instant_in_spring(facility):
    day = date(2026, 3, 29)
    first = _shift(facility, time(1), time(2, 30), sort_order=1)
    _shift(facility, time(2, 30), time(3, 30), sort_order=2)
    night = _shift(facility, time(3, 30), time(1), sort_order=3)
    assert next_shift(facility, Shift(day, first)) == Shift(day, night)


def test_a_frozen_note_deadline_stays_as_stored(facility, staff_user):
    day = date(2026, 10, 25)
    first = Shift(day, _shift(facility, time(1), time(2, 15)))
    _shift(facility, time(2, 15), time(9))
    _shift(facility, time(2, 45), time(2, 45))
    note = save_note(facility, first, staff_user, "Original", now=datetime(2026, 10, 25, 0, 30, tzinfo=UTC))
    frozen = datetime(2026, 10, 25, 0, 45, tzinfo=UTC)
    note.editable_until = frozen
    note.save(update_fields=["editable_until"])

    with pytest.raises(ValidationError):
        save_note(facility, first, staff_user, "Updated", now=datetime(2026, 10, 25, 0, 50, tzinfo=UTC))
    note.refresh_from_db()
    assert note.editable_until == frozen


@pytest.mark.parametrize("empty_order", [1, 3])
def test_empty_window_sharing_a_start_never_wins_the_handover(client, facility, staff_user, empty_order):
    day = date(2026, 10, 25)
    first = Shift(day, _shift(facility, time(0), time(1), sort_order=0))
    TimeFilter.objects.create(
        facility=facility, label="Empty", start_time=time(2, 45), end_time=time(2, 45), sort_order=empty_order
    )
    regular = _shift(facility, time(2, 45), time(9), sort_order=2)
    now = datetime(2026, 10, 25, 0, 50, tzinfo=UTC)

    assert next_shift(facility, first) == Shift(day, regular)
    assert _handover_shift(client, staff_user, now) == first
    note = save_note(facility, first, staff_user, "Follow up", now=now)
    note.refresh_from_db()
    assert note.editable_until == datetime(2026, 10, 25, 8, tzinfo=UTC)


@pytest.mark.parametrize("route", ["core:zeitstrom", "core:handover"])
@pytest.mark.parametrize(
    ("day", "times"),
    [
        (date(2026, 3, 22), {"Night": "20:00–02:45 (+1)", "Bridge": "02:45–03:15", "Early": "03:15–09:00"}),
        (date(2026, 3, 28), {"Night": "20:00–03:15 (+1)", "Bridge": "02:45–03:15", "Early": "03:15–09:00"}),
        (date(2026, 3, 29), {"Night": "20:00–02:45 (+1)", "Bridge": "03:15–03:15", "Early": "03:15–09:00"}),
    ],
    ids=["ordinary", "night-before", "spring-gap"],
)
def test_the_shift_choice_names_the_times_of_the_chosen_day(client, facility, staff_user, route, day, times):
    """The wide list, the narrow header after a change and the narrow header on opening name the same times."""
    bounds = {"Night": (time(20), time(2, 45)), "Bridge": (time(2, 45), time(3, 15)), "Early": (time(3, 15), time(9))}
    shifts = {
        label: TimeFilter.objects.create(
            facility=facility, label=label, start_time=start, end_time=end, sort_order=position
        )
        for position, (label, (start, end)) in enumerate(bounds.items())
    }
    client.force_login(staff_user)

    for chosen, shift in shifts.items():
        page = client.get(reverse(route), {"date": day.isoformat(), "time_filter": str(shift.pk)}).content.decode()
        options = re.findall(r'data-label="([^"]*)" data-range="([^"]*)"[^>]*>([^<]*)</option>', page)
        assert options == [("Ganzer Tag", "", "Ganzer Tag")] + [
            (label, span, f"{label} · {span}") for label, span in times.items()
        ]
        assert re.search(r"data-sheet-range>([^<]*)<", page)[1] == times[chosen]
