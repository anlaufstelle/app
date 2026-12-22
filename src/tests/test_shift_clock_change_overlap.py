"""Independent shifts never share an instant at either clock change (#3339).

Two shifts that do not overlap on the clock can still overlap once their
bounds are resolved on a clock change day: a skipped end follows the nominal
duration, a repeated end takes its second occurrence, and a start without a
predecessor in the repeated hour takes its first occurrence. The contested
time belongs to the starting shift, so the outgoing shift ends where the next
shift starts on the clock. Shifts that overlap on the clock, real breaks and
directly adjacent shifts keep their bounds.
"""

import csv
import uuid
from collections import Counter
from datetime import UTC, date, datetime, time, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest
from django.contrib.contenttypes.models import ContentType
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from core.models import Activity, DocumentType, Event, TimeFilter, WorkItem
from core.services.activity_list import activity_list
from core.services.case.handover import build_handover_summary
from core.services.case.handover_note import Shift, compute_shift_window, current_shift, next_shift
from core.services.events import build_feed_items, build_tally_summary, current_tally_context, get_time_range
from core.services.events.feed import shift_window_covers
from core.services.events.list_filters import event_list_queryset, filter_occurrence_window
from core.services.system.export import export_events_csv
from core.services.zeitstrom_display import format_shift_window
from core.services.zeitstrom_filters import resolve_zeitstrom_state
from core.services.zeitstrom_watch import _feed_projection

pytestmark = pytest.mark.django_db

TICK = timedelta(microseconds=1)
LOW, HIGH = uuid.UUID(int=1), uuid.UUID(int=2)

SPRING = date(2026, 3, 29)  # Berlin skips 02:00-02:59
AUTUMN = date(2026, 10, 25)  # Berlin repeats 02:00-02:59
REGULAR = date(2026, 6, 22)

# day, night bounds, next shift bounds, night start, change instant, nominal
# night end, next shift end and the clock time shown at the change.
EXAMPLES = {
    # 20:00-02:45 would last its 6:45 until 03:45 summer time; 03:15-09:00 starts at 03:15.
    "spring": (
        SPRING,
        (time(20), time(2, 45)),
        (time(3, 15), time(9)),
        datetime(2026, 3, 28, 19, tzinfo=UTC),
        datetime(2026, 3, 29, 1, 15, tzinfo=UTC),
        datetime(2026, 3, 29, 1, 45, tzinfo=UTC),
        datetime(2026, 3, 29, 7, tzinfo=UTC),
        "03:15",
    ),
    # 20:00-02:15 would end at the second 02:15; 02:45-09:00 starts at the first 02:45.
    "autumn": (
        AUTUMN,
        (time(20), time(2, 15)),
        (time(2, 45), time(9)),
        datetime(2026, 10, 24, 18, tzinfo=UTC),
        datetime(2026, 10, 25, 0, 45, tzinfo=UTC),
        datetime(2026, 10, 25, 1, 15, tzinfo=UTC),
        datetime(2026, 10, 25, 8, tzinfo=UTC),
        "02:45",
    ),
}

# Sort order and primary key of (night, next shift); the result depends on neither.
ORDERS = {
    "night-sorted-first": ((1, LOW), (2, HIGH)),
    "next-sorted-first": ((2, LOW), (1, HIGH)),
    "same-sort-night-lower-key": ((0, LOW), (0, HIGH)),
    "same-sort-next-lower-key": ((0, HIGH), (0, LOW)),
}


def _window(facility, label, bounds, order=(0, None), **kwargs):
    sort_order, pk = order
    if pk is not None:
        kwargs["id"] = pk
    return TimeFilter.objects.create(
        facility=facility, label=label, start_time=bounds[0], end_time=bounds[1], sort_order=sort_order, **kwargs
    )


def _pair(facility, example, order="night-sorted-first"):
    day, night_bounds, next_bounds, *_ = EXAMPLES[example]
    night_order, next_order = ORDERS[order]
    night = _window(facility, "Night", night_bounds, night_order)
    following = _window(facility, "Morning", next_bounds, next_order)
    return Shift(day - timedelta(days=1), night), Shift(day, following)


def _active(facility):
    return list(TimeFilter.objects.for_facility(facility).filter(is_active=True).order_by("sort_order", "pk"))


def _args(shift):
    return shift.shift_date, shift.time_filter


def _utc(bounds):
    return tuple(moment.astimezone(UTC) for moment in bounds)


def _owners(facility, day, moment):
    """Every active shift starting the day before or on ``day`` whose window covers ``moment``."""
    windows = _active(facility)
    return [
        Shift(shift_date, window)
        for shift_date in (day - timedelta(days=1), day)
        for window in windows
        if shift_window_covers(*get_time_range(shift_date, window, time_filters=windows), moment)
    ]


@pytest.mark.parametrize("order", ORDERS)
@pytest.mark.parametrize("example", EXAMPLES)
def test_outgoing_shift_ends_where_the_next_shift_starts_on_the_clock(facility, example, order):
    _day, _n, _f, night_start, change, _nominal, next_end, _label = EXAMPLES[example]
    night, following = _pair(facility, example, order)

    for windows in (None, _active(facility)):
        night_bounds = get_time_range(night.shift_date, night.time_filter, time_filters=windows)
        next_bounds = get_time_range(following.shift_date, following.time_filter, time_filters=windows)
        assert _utc(next_bounds) == (change, next_end)
        assert _utc(night_bounds) == (night_start, change)
        # The shown end is the clock time at which the next shift starts.
        assert night_bounds[1].isoformat() == next_bounds[0].isoformat()


@pytest.mark.parametrize("order", ORDERS)
@pytest.mark.parametrize("example", EXAMPLES)
def test_each_instant_around_the_overlap_belongs_to_one_shift(facility, example, order):
    day, *_, change, nominal_end, _next_end, _label = EXAMPLES[example]
    night, following = _pair(facility, example, order)
    moments = {
        change - timedelta(minutes=10): night,
        change - TICK: night,
        change: following,
        change + timedelta(minutes=15): following,
        nominal_end - TICK: following,
        nominal_end: following,
        nominal_end + timedelta(minutes=15): following,
    }

    for moment, expected in moments.items():
        assert _owners(facility, day, moment) == [expected], moment
        assert current_shift(facility, now=moment) == expected, moment
        context = current_tally_context(facility, now=moment)
        assert (context.shift_date, context.time_filter) == (expected.shift_date, expected.time_filter), moment


@pytest.mark.parametrize("example", EXAMPLES)
def test_timeline_tally_lists_and_handover_show_a_contact_in_one_shift(
    facility, staff_user, admin_user, doc_type_contact, example
):
    day, *_, change, nominal_end, _next_end, _label = EXAMPLES[example]
    night, following = _pair(facility, example)
    before, inside, after = change - timedelta(minutes=10), change + timedelta(minutes=15), nominal_end + TICK
    owners = {before: night, inside: following, after: following}
    contacts = {
        moment: Event.objects.create(facility=facility, document_type=doc_type_contact, occurred_at=moment)
        for moment in owners
    }
    tallies = {
        moment: Event.objects.create(
            facility=facility,
            document_type=doc_type_contact,
            occurred_at=moment,
            is_anonymous=True,
            created_via=Event.CreatedVia.TALLY,
        )
        for moment in owners
    }
    events = Event.objects.for_facility(facility)

    for shift, live_moment in ((night, before), (following, after + timedelta(minutes=15))):
        mine = [moment for moment, owner in owners.items() if owner == shift]
        contact_ids = {contacts[moment].pk for moment in mine}
        wanted = contact_ids | {tallies[moment].pk for moment in mine}

        feed = build_feed_items(facility, shift.shift_date, "events", shift.time_filter, staff_user)
        assert {item["object"].pk for item in feed if item["type"] == "event"} == contact_ids, shift
        assert sum(item["object"]["total"] for item in feed if item["type"] == "tally_group") == len(mine)

        params = {"date": shift.shift_date.isoformat(), "time_filter": str(shift.time_filter.pk), "type": "events"}
        state = resolve_zeitstrom_state(params, facility, today=day, now=after + timedelta(hours=1))
        assert (state.target_date, state.time_filter) == (shift.shift_date, shift.time_filter)
        projection = _feed_projection(facility, staff_user, state)
        assert {value[0] for kind, value in projection if kind == "event"} == {str(pk) for pk in contact_ids}
        assert sum(value["total"] for kind, value in projection if kind == "tally_group") == len(mine)

        for day_window in (True, False):
            listed = filter_occurrence_window(
                events, shift.shift_date, shift.shift_date, shift.time_filter, day_window=day_window
            )
            assert set(listed.values_list("pk", flat=True)) == wanted, (shift, day_window)
        period = filter_occurrence_window(events, day - timedelta(days=1), day, shift.time_filter)
        assert set(period.values_list("pk", flat=True)) == wanted, shift

        context = current_tally_context(facility, now=live_moment)
        assert (context.shift_date, context.time_filter) == (shift.shift_date, shift.time_filter)
        assert build_tally_summary(facility, staff_user, context=context)["tally_total"] == len(mine)

        handover = build_handover_summary(facility, shift.shift_date, shift.time_filter, staff_user)
        assert handover["stats"]["events_total"] == len(wanted), shift

    # "Whole day" lists every contact of the day exactly once.
    whole_day = build_feed_items(facility, day, "events", None, staff_user)
    assert Counter(item["object"].pk for item in whole_day if item["type"] == "event") == Counter(
        contact.pk for contact in contacts.values()
    )
    assert sum(item["object"]["total"] for item in whole_day if item["type"] == "tally_group") == len(tallies)
    listed = filter_occurrence_window(events, day, day, None, day_window=True)
    assert Counter(listed.values_list("pk", flat=True)) == Counter(event.pk for event in events)
    rows = list(csv.reader(export_events_csv(facility, day, day, user=admin_user)))
    assert len(rows[2:]) == len(contacts) + len(tallies)


@pytest.mark.parametrize("order", ["night-sorted-first", "next-sorted-first"])
@pytest.mark.parametrize("example", EXAMPLES)
def test_handover_closes_the_night_shift_where_the_next_shift_starts(facility, staff_user, example, order):
    day, *_, change, _nominal_end, _next_end, label = EXAMPLES[example]
    night, following = _pair(facility, example, order)
    inside = change + timedelta(minutes=15)

    handover = resolve_zeitstrom_state({"view": "uebergabe"}, facility, today=day, now=inside)
    assert Shift(handover.target_date, handover.time_filter) == night
    assert handover.live_context.time_filter == following.time_filter
    window = compute_shift_window(facility, night)
    assert window.window_end.astimezone(UTC) == change
    summary = build_handover_summary(facility, night.shift_date, night.time_filter, staff_user)
    assert summary["shift_range"] == f"20:00 – {label}"
    assert format_shift_window(*get_time_range(night.shift_date, night.time_filter)) == f"20:00–{label} (+1)"


def test_both_occurrences_of_a_repeated_clock_time_in_autumn(facility):
    night, following = _pair(facility, "autumn")
    # On 25 October 2026 the first occurrence is two hours, the second one hour ahead of UTC.
    for clock, first_owner, second_owner in (
        (time(2, 10), night, following),
        (time(2, 30), night, following),
        (time(2, 50), following, following),
    ):
        local = datetime.combine(AUTUMN, clock, UTC)
        for moment, expected in ((local - timedelta(hours=2), first_owner), (local - timedelta(hours=1), second_owner)):
            assert _owners(facility, AUTUMN, moment) == [expected], moment
            assert current_shift(facility, now=moment) == expected, moment


# Rosters without an overlap on the clock, including a single shift that
# follows on itself and a short shift between the night and the next start.
@pytest.mark.parametrize("backwards", [False, True], ids=["in-order", "reversed"])
@pytest.mark.parametrize(
    ("day", "roster"),
    [
        (SPRING, [(time(20), time(2, 45)), (time(2, 45), time(3, 15)), (time(3, 15), time(9))]),
        (SPRING, [(time(1), time(2, 30)), (time(2, 30), time(3)), (time(3), time(1))]),
        (SPRING, [(time(3), time(2, 45))]),
        (AUTUMN, [(time(22), time(2)), (time(2), time(2, 15)), (time(2, 30), time(22))]),
    ],
    ids=["spring-short-shift", "spring-around-the-clock", "spring-single-shift", "autumn-short-shift"],
)
def test_shifts_of_a_longer_roster_never_overlap(facility, day, roster, backwards):
    windows = [_window(facility, f"Shift {index}", bounds, (index, None)) for index, bounds in enumerate(roster)]
    if backwards:
        windows.reverse()
    for loaded in (None, windows):
        spans = [
            _utc(get_time_range(day + timedelta(days=offset), window, time_filters=loaded))
            for offset in (-1, 0, 1)
            for window in windows
        ]
        # A shift can lose all of its time on such a day (#3353); it then covers nothing.
        spans = sorted(span for span in spans if span[0] < span[1])
        assert [(first, second) for first, second in zip(spans, spans[1:], strict=False) if first[1] > second[0]] == []


@pytest.mark.parametrize("example", EXAMPLES)
def test_tally_entries_are_counted_and_undone_in_the_starting_shift(
    client, facility, staff_user, doc_type_contact, example
):
    day, *_, change, nominal_end, next_end, _label = EXAMPLES[example]
    night, following = _pair(facility, example)
    client.force_login(staff_user)
    url = reverse("core:tally_increment")

    def params(shift, window):
        return {
            "document_type": str(doc_type_contact.pk),
            "date": shift.shift_date.isoformat(),
            "time_filter": str(shift.time_filter.pk),
            "tally_window_start": window[0].isoformat(),
            "tally_window_end": window[1].isoformat(),
            "idempotency_key": uuid.uuid4().hex,
        }

    def tallied(shift):
        feed = build_feed_items(facility, shift.shift_date, "events", shift.time_filter, staff_user)
        return sum(item["object"]["total"] for item in feed if item["type"] == "tally_group")

    for moment in (change, change + timedelta(minutes=15), nominal_end - TICK):
        with patch("django.utils.timezone.now", return_value=moment):
            # The night shift is over: its own window no longer accepts an entry.
            for window in (_utc(get_time_range(*_args(night))), (change - timedelta(hours=1), nominal_end)):
                assert client.post(url, params(night, window), HTTP_HX_REQUEST="true").status_code == 400
            assert not Event.objects.for_facility(facility).filter(is_deleted=False).exists()

            created = client.post(url, params(following, (change, next_end)), HTTP_HX_REQUEST="true")
            assert created.status_code == 200
            event = Event.objects.for_facility(facility).get(is_deleted=False)
            assert (event.occurred_at, event.created_via) == (moment, Event.CreatedVia.TALLY)
            assert created.context["tally_summary"]["time_filter"] == following.time_filter
            assert created.context["tally_summary"]["shift_date"] == day
            assert created.context["tally_summary"]["tally_total"] == 1
            assert (tallied(night), tallied(following)) == (0, 1)

            undone = client.post(
                reverse("core:tally_undo"),
                {**params(following, (change, next_end)), "token": created.context["tally_undo_token"]},
                HTTP_HX_REQUEST="true",
            )
            assert undone.status_code == 200
            event.refresh_from_db()
            assert event.is_deleted
            assert undone.context["tally_summary"]["time_filter"] == following.time_filter
            assert undone.context["tally_summary"]["tally_total"] == 0
            assert (tallied(night), tallied(following)) == (0, 0)

    # One tick earlier the entry still belongs to the night shift.
    with patch("django.utils.timezone.now", return_value=change - TICK):
        window = _utc(get_time_range(*_args(night)))
        assert client.post(url, params(night, window), HTTP_HX_REQUEST="true").status_code == 200
    assert (tallied(night), tallied(following)) == (1, 0)


@pytest.mark.parametrize("example", EXAMPLES)
def test_handover_highlights_name_an_entry_in_one_shift(facility, staff_user, client_identified, example):
    day, *_, change, nominal_end, _next_end, _label = EXAMPLES[example]
    night, following = _pair(facility, example)
    crisis = DocumentType.objects.create(facility=facility, name="Crisis", system_type=DocumentType.SystemType.CRISIS)
    ban = DocumentType.objects.create(
        facility=facility, name="Ban", system_type=DocumentType.SystemType.BAN, min_contact_stage="identified"
    )
    expected = {night: set(), following: set()}
    for moment, owner in (
        (change - TICK, night),
        (change, following),
        (change + timedelta(minutes=15), following),
        (nominal_end - TICK, following),
        (nominal_end, following),
    ):
        task = WorkItem.objects.create(
            facility=facility,
            created_by=staff_user,
            item_type=WorkItem.ItemType.TASK,
            title="Task",
            priority="urgent",
            status="done",
        )
        WorkItem.objects.filter(pk=task.pk).update(created_at=moment, updated_at=moment)
        expected[owner] |= {
            ("task", task.pk),
            *(
                (
                    kind,
                    Event.objects.create(
                        facility=facility, document_type=document_type, client=client_identified, occurred_at=moment
                    ).pk,
                )
                for kind, document_type in (("crisis", crisis), ("ban", ban))
            ),
        }

    for shift, entries in expected.items():
        summary = build_handover_summary(facility, shift.shift_date, shift.time_filter, staff_user)
        assert Counter((item["type"], item["object"].pk) for item in summary["highlights"]) == Counter(entries), shift
        count = len(entries) // 3
        stats = summary["stats"]
        assert (stats["events_total"], stats["bans_new"]) == (2 * count, count)
        assert (stats["workitems_new"], stats["workitems_completed"]) == (count, count)


# Roster, moment, automatic handover and the shift running at that moment. The
# middle shift keeps no time on the change day and never hides a real shift.
@pytest.mark.parametrize("backwards", [False, True], ids=["in-order", "reversed"])
@pytest.mark.parametrize(
    ("day", "roster", "moment", "handed_over", "running"),
    [
        (
            AUTUMN,
            [(time(22), time(2)), (time(2), time(2, 15)), (time(2, 30), time(22))],
            datetime(2026, 10, 25, 1, 20, tzinfo=UTC),
            (AUTUMN - timedelta(days=1), 0),
            (AUTUMN, 2),
        ),
        (
            SPRING,
            [(time(2, 45), time(3, 15)), (time(3, 15), time(3, 35))],
            datetime(2026, 3, 29, 1, 25, tzinfo=UTC),
            (SPRING - timedelta(days=1), 1),
            (SPRING, 1),
        ),
    ],
    ids=["autumn", "spring"],
)
def test_automatic_handover_skips_a_shift_that_keeps_no_time_on_the_change_day(
    facility, day, roster, moment, handed_over, running, backwards
):
    order = reversed(range(len(roster))) if backwards else range(len(roster))
    windows = [
        _window(facility, f"Shift {index}", bounds, (position, None))
        for index, (position, bounds) in enumerate(zip(order, roster, strict=True))
    ]
    state = resolve_zeitstrom_state({"view": "uebergabe"}, facility, today=day, now=moment)
    assert (state.target_date, windows.index(state.time_filter)) == handed_over
    live = state.live_context
    assert (live.shift_date, windows.index(live.time_filter)) == running


@pytest.mark.parametrize("last_order", [1, 3], ids=["last-shift-sorted-first", "last-shift-sorted-last"])
def test_a_short_shift_falls_out_when_the_next_one_starts_in_the_first_repeated_hour(facility, last_order):
    night = Shift(AUTUMN - timedelta(days=1), _window(facility, "Night", (time(22), time(2)), (2, None)))
    short = Shift(AUTUMN, _window(facility, "Short", (time(2), time(2, 15)), (2, None)))
    last = Shift(AUTUMN, _window(facility, "Last", (time(2, 30), time(22)), (last_order, None)))
    change = datetime(2026, 10, 25, 0, 30, tzinfo=UTC)

    for windows in (None, _active(facility)):
        assert _utc(get_time_range(*_args(night), time_filters=windows))[1] == change
        short_bounds = _utc(get_time_range(*_args(short), time_filters=windows))
        assert short_bounds[0] == short_bounds[1]
        assert _utc(get_time_range(*_args(last), time_filters=windows))[0] == change
        assert next_shift(facility, night, time_filters=windows) == last
    for minutes in (0, 15, 30, 40, 60):
        assert _owners(facility, AUTUMN, change + timedelta(minutes=minutes)) == [last]


@pytest.mark.parametrize("bridge_order", [1, 3], ids=["bridge-sorted-first", "bridge-sorted-last"])
def test_night_shift_keeps_its_time_when_only_a_dropped_shift_follows(
    facility, staff_user, doc_type_contact, bridge_order
):
    # 02:45-03:15 starts at a skipped clock time and holds no time on this day.
    bridge = _window(facility, "Bridge", (time(2, 45), time(3, 15)), (bridge_order, None))
    night = _window(facility, "Night", (time(20), time(2, 45)), (2, None))
    shift = Shift(SPRING - timedelta(days=1), night)
    nominal_end = datetime(2026, 3, 29, 1, 45, tzinfo=UTC)
    inside = nominal_end - timedelta(minutes=15)
    contact = Event.objects.create(facility=facility, document_type=doc_type_contact, occurred_at=inside)

    # Nobody takes over at 03:15, so the night shift lasts its 6:45 until 03:45.
    for windows in (None, [night, bridge], [bridge, night]):
        assert _utc(get_time_range(*_args(shift), time_filters=windows))[1] == nominal_end
    assert current_shift(facility, now=inside) == shift
    assert current_shift(facility, now=nominal_end - TICK) == shift
    feed = build_feed_items(facility, shift.shift_date, "events", night, staff_user)
    assert {item["object"].pk for item in feed} == {contact.pk}
    assert build_feed_items(facility, SPRING, "events", bridge, staff_user) == []


# Roster and the shifts that hold time around the change, as index, start and
# end in UTC. Shifts that drop out in between never decide where the night ends.
CHAINS = {
    "spring-one-dropped": (
        SPRING,
        [(time(20), time(2, 45)), (time(2, 45), time(3, 15)), (time(3, 15), time(20))],
        [(0, (28, 19, 0), (29, 1, 15)), (2, (29, 1, 15), (29, 18, 0))],
    ),
    "spring-two-dropped": (
        SPRING,
        [(time(20), time(2, 30)), (time(2, 30), time(2, 45)), (time(2, 45), time(3, 15)), (time(3, 15), time(20))],
        [(0, (28, 19, 0), (29, 1, 15)), (3, (29, 1, 15), (29, 18, 0))],
    ),
    "spring-break-after-the-dropped-one": (
        SPRING,
        [(time(20), time(2, 45)), (time(2, 45), time(3, 15)), (time(3, 30), time(20))],
        [(0, (28, 19, 0), (29, 1, 30)), (2, (29, 1, 30), (29, 18, 0))],
    ),
    "spring-next-start-after-the-nominal-end": (
        SPRING,
        [(time(20), time(2, 45)), (time(2, 45), time(3, 15)), (time(4), time(20))],
        [(0, (28, 19, 0), (29, 1, 45)), (2, (29, 2, 0), (29, 18, 0))],
    ),
    "autumn-one-dropped": (
        AUTUMN,
        [(time(22), time(2)), (time(2), time(2, 15)), (time(2, 30), time(22))],
        [(0, (24, 20, 0), (25, 0, 30)), (2, (25, 0, 30), (25, 21, 0))],
    ),
    "autumn-two-dropped": (
        AUTUMN,
        [(time(22), time(2)), (time(2), time(2, 10)), (time(2, 10), time(2, 20)), (time(2, 30), time(22))],
        [(0, (24, 20, 0), (25, 0, 30)), (3, (25, 0, 30), (25, 21, 0))],
    ),
}


@pytest.mark.parametrize("backwards", [False, True], ids=["in-order", "reversed"])
@pytest.mark.parametrize("case", CHAINS)
def test_the_next_shift_that_holds_time_decides_where_the_night_ends(facility, case, backwards):
    day, roster, expected = CHAINS[case]
    windows = [_window(facility, f"Shift {index}", bounds, (index, None)) for index, bounds in enumerate(roster)]
    loaded = windows[::-1] if backwards else windows
    expected = [
        (index, *(datetime(day.year, day.month, *moment, tzinfo=UTC) for moment in moments))
        for index, *moments in expected
    ]
    for given in (None, loaded):
        # The night shift starts the day before, all others on the change day.
        spans = [
            (index, *_utc(get_time_range(day - timedelta(days=index == 0), window, time_filters=given)))
            for index, window in enumerate(windows)
        ]
        assert [span for span in spans if span[1] < span[2]] == expected


# Zone, change day, night bounds, next shift bounds, change instant and nominal night end.
HALF_HOUR_CHANGES = {
    # Lord Howe Island goes back from 02:00 to 01:30 and forward from 02:00 to 02:30.
    "repeated-half-hour": (
        date(2026, 4, 5),
        (time(20), time(1, 35)),
        (time(1, 45), time(9)),
        datetime(2026, 4, 4, 14, 45, tzinfo=UTC),
        datetime(2026, 4, 4, 15, 5, tzinfo=UTC),
    ),
    "skipped-half-hour": (
        date(2026, 10, 4),
        (time(20), time(2, 15)),
        (time(2, 35), time(9)),
        datetime(2026, 10, 3, 15, 35, tzinfo=UTC),
        datetime(2026, 10, 3, 15, 45, tzinfo=UTC),
    ),
}


@pytest.mark.parametrize("night_order", [1, 3], ids=["night-sorted-first", "next-sorted-first"])
@pytest.mark.parametrize("case", HALF_HOUR_CHANGES)
def test_a_half_hour_clock_change_follows_the_same_rule(facility, case, night_order):
    day, night_bounds, next_bounds, change, nominal_end = HALF_HOUR_CHANGES[case]
    night = Shift(day - timedelta(days=1), _window(facility, "Night", night_bounds, (night_order, None)))
    following = Shift(day, _window(facility, "Morning", next_bounds, (2, None)))
    with timezone.override(ZoneInfo("Australia/Lord_Howe")):
        for windows in (None, _active(facility)):
            assert _utc(get_time_range(*_args(night), time_filters=windows))[1] == change
            assert _utc(get_time_range(*_args(following), time_filters=windows))[0] == change
        for moment, expected in (
            (change - TICK, night),
            (change, following),
            (nominal_end - TICK, following),
            (nominal_end, following),
        ):
            assert _owners(facility, day, moment) == [expected], moment
            assert current_shift(facility, now=moment) == expected, moment


@pytest.mark.parametrize("example", EXAMPLES)
def test_a_zone_without_clock_changes_keeps_the_break(facility, django_assert_num_queries, example):
    day, night_bounds, next_bounds, *_ = EXAMPLES[example]
    zone = ZoneInfo("Asia/Tokyo")
    night, following = _pair(facility, example)
    with timezone.override(zone):
        with django_assert_num_queries(0):
            night_end = get_time_range(*_args(night))[1]
            next_start = get_time_range(*_args(following))[0]
        assert night_end == datetime.combine(day, night_bounds[1], zone)
        assert next_start == datetime.combine(day, next_bounds[0], zone)
        assert _owners(facility, day, night_end) == []
        assert _owners(facility, day, next_start) == [following]


@pytest.mark.parametrize("example", EXAMPLES)
def test_shifts_are_read_once_and_only_for_a_skipped_or_repeated_end(facility, django_assert_num_queries, example):
    night, _following = _pair(facility, example)
    # More starts in the repeated hour must not add queries of their own.
    _window(facility, "Later", (time(2, 50), time(10)))
    _window(facility, "Latest", (time(2, 55), time(11)))
    loaded = _active(facility)
    with django_assert_num_queries(1):
        bounds = get_time_range(*_args(night))
    with django_assert_num_queries(0):
        assert get_time_range(*_args(night), time_filters=loaded) == bounds


@pytest.mark.parametrize(
    ("shift_date", "end", "end_utc"),
    [
        (REGULAR, time(2, 45), datetime(2026, 6, 23, 0, 45, tzinfo=UTC)),
        (SPRING - timedelta(days=1), time(1, 59), datetime(2026, 3, 29, 0, 59, tzinfo=UTC)),
        (SPRING - timedelta(days=1), time(3), datetime(2026, 3, 29, 1, tzinfo=UTC)),
        (AUTUMN - timedelta(days=1), time(1, 59), datetime(2026, 10, 24, 23, 59, tzinfo=UTC)),
        (AUTUMN - timedelta(days=1), time(3), datetime(2026, 10, 25, 2, tzinfo=UTC)),
    ],
    ids=["regular-day", "before-skipped-hour", "after-skipped-hour", "before-repeated-hour", "after-repeated-hour"],
)
def test_an_end_that_occurs_once_reads_no_other_shift(facility, django_assert_num_queries, shift_date, end, end_utc):
    night = _window(facility, "Night", (time(20), end))
    _window(facility, "Morning", (time(3, 15), time(9)))
    with django_assert_num_queries(0):
        assert get_time_range(shift_date, night)[1].astimezone(UTC) == end_utc


@pytest.mark.parametrize("example", EXAMPLES)
def test_a_window_without_a_facility_reads_no_other_shift(facility, django_assert_num_queries, example):
    day, night_bounds, next_bounds, _start, change, nominal_end, *_ = EXAMPLES[example]
    _window(facility, "Morning", next_bounds)
    draft = TimeFilter(label="Draft", start_time=night_bounds[0], end_time=night_bounds[1])
    planned = [TimeFilter(label="Planned", start_time=next_bounds[0], end_time=next_bounds[1])]
    with django_assert_num_queries(0):
        assert get_time_range(day - timedelta(days=1), draft)[1].astimezone(UTC) == nominal_end
        # A given list still applies, for example in a preview.
        assert get_time_range(day - timedelta(days=1), draft, time_filters=planned)[1].astimezone(UTC) == change


def _last_sunday(year, month):
    last = date(year, month, 31)  # Both change months have 31 days.
    return last - timedelta(days=(last.weekday() + 1) % 7)


@pytest.mark.parametrize("years", [1, 5, 10])
@pytest.mark.parametrize("example", EXAMPLES)
def test_a_shift_filter_reads_the_shifts_once_for_any_period(
    facility, staff_user, client_identified, doc_type_contact, example, years
):
    example_day, *_, change, _nominal, _next_end, _label = EXAMPLES[example]
    night, following = _pair(facility, example)
    person_type = ContentType.objects.get_for_model(client_identified)
    expected = {night: set(), following: set()}
    for year in range(2027 - years, 2027):
        day_change = datetime.combine(_last_sunday(year, example_day.month), change.time(), UTC)
        for moment, owner in ((day_change - TICK, night), (day_change + timedelta(minutes=15), following)):
            Event.objects.create(facility=facility, document_type=doc_type_contact, occurred_at=moment)
            Activity.objects.create(
                facility=facility,
                actor=staff_user,
                verb=Activity.Verb.UPDATED,
                occurred_at=moment,
                target_type=person_type,
                target_id=client_identified.pk,
            )
            expected[owner].add(moment)

    period = {"date_from": f"{2027 - years}-01-01", "date_to": "2026-12-31"}
    for shift, moments in expected.items():
        params = {**period, "time_filter": str(shift.time_filter.pk)}
        for entries in (
            lambda params=params: event_list_queryset(facility, staff_user, params),
            lambda params=params: activity_list(facility, staff_user, params)[0],
        ):
            with CaptureQueriesContext(connection) as queries:
                found = {entry.occurred_at for entry in entries()}
            assert found == moments, shift
            assert sum(TimeFilter._meta.db_table in query["sql"] for query in queries) == 1, shift


# Controls that already hold and must keep holding.

# day, night bounds, next shift bounds, night end and next start in UTC.
BREAKS = {
    "regular-day": (
        REGULAR,
        (time(20), time(2, 45)),
        (time(3, 15), time(9)),
        datetime(2026, 6, 22, 0, 45, tzinfo=UTC),
        datetime(2026, 6, 22, 1, 15, tzinfo=UTC),
    ),
    "spring-end-in-the-gap": (
        SPRING,
        (time(20), time(2, 30)),
        (time(3, 45), time(9)),
        datetime(2026, 3, 29, 1, 30, tzinfo=UTC),
        datetime(2026, 3, 29, 1, 45, tzinfo=UTC),
    ),
    "spring-end-before-the-gap": (
        SPRING,
        (time(20), time(1, 30)),
        (time(3, 30), time(9)),
        datetime(2026, 3, 29, 0, 30, tzinfo=UTC),
        datetime(2026, 3, 29, 1, 30, tzinfo=UTC),
    ),
    "autumn-end-in-the-repeated-hour": (
        AUTUMN,
        (time(20), time(2, 15)),
        (time(3, 30), time(9)),
        datetime(2026, 10, 25, 1, 15, tzinfo=UTC),
        datetime(2026, 10, 25, 2, 30, tzinfo=UTC),
    ),
    "autumn-end-before-the-repeated-hour": (
        AUTUMN,
        (time(20), time(1, 30)),
        (time(3, 30), time(9)),
        datetime(2026, 10, 24, 23, 30, tzinfo=UTC),
        datetime(2026, 10, 25, 2, 30, tzinfo=UTC),
    ),
}


@pytest.mark.parametrize("case", BREAKS)
def test_a_real_break_between_shifts_stays_unassigned(facility, case):
    day, night_bounds, next_bounds, night_end, next_start = BREAKS[case]
    night = Shift(day - timedelta(days=1), _window(facility, "Night", night_bounds, (1, None)))
    following = Shift(day, _window(facility, "Morning", next_bounds, (2, None)))

    for windows in (None, _active(facility)):
        assert get_time_range(night.shift_date, night.time_filter, time_filters=windows)[1].astimezone(UTC) == night_end
        assert get_time_range(day, following.time_filter, time_filters=windows)[0].astimezone(UTC) == next_start
    middle = night_end + (next_start - night_end) / 2
    for moment, expected in (
        (night_end - TICK, [night]),
        (night_end, []),
        (middle, []),
        (next_start - TICK, []),
        (next_start, [following]),
    ):
        assert _owners(facility, day, moment) == expected, moment
        assert current_tally_context(facility, now=moment).time_filter == (
            expected[0].time_filter if expected else None
        )


# Shifts that overlap on the clock keep their overlap: night end and next start in UTC.
@pytest.mark.parametrize(
    ("day", "night_end", "next_start"),
    [
        (SPRING, datetime(2026, 3, 29, 1, 45, tzinfo=UTC), datetime(2026, 3, 29, 1, 30, tzinfo=UTC)),
        (AUTUMN, datetime(2026, 10, 25, 1, 45, tzinfo=UTC), datetime(2026, 10, 25, 0, 30, tzinfo=UTC)),
    ],
    ids=["spring", "autumn"],
)
def test_shifts_that_overlap_on_the_clock_keep_their_bounds(facility, day, night_end, next_start):
    night = _window(facility, "Night", (time(20), time(2, 45)))
    following = _window(facility, "Morning", (time(2, 30), time(9)))
    for windows in (None, _active(facility)):
        assert get_time_range(day - timedelta(days=1), night, time_filters=windows)[1].astimezone(UTC) == night_end
        assert get_time_range(day, following, time_filters=windows)[0].astimezone(UTC) == next_start


# Only an active shift with a duration takes over the contested time.
@pytest.mark.parametrize(
    ("bounds", "is_active"),
    [((time(3, 15), time(9)), False), ((time(3, 15), time(3, 15)), True)],
    ids=["inactive-next-shift", "next-window-without-duration"],
)
def test_only_a_planned_next_shift_shortens_the_night_shift(facility, bounds, is_active):
    night = _window(facility, "Night", (time(20), time(2, 45)))
    _window(facility, "Next", bounds, is_active=is_active)
    nominal_end = datetime(2026, 3, 29, 1, 45, tzinfo=UTC)
    for windows in (None, _active(facility)):
        assert get_time_range(SPRING - timedelta(days=1), night, time_filters=windows)[1].astimezone(UTC) == nominal_end


@pytest.mark.parametrize("example", EXAMPLES)
def test_a_shift_of_another_facility_leaves_the_night_shift_alone(facility, second_facility, example):
    day, night_bounds, next_bounds, night_start, change, nominal_end, *_ = EXAMPLES[example]
    night = Shift(day - timedelta(days=1), _window(facility, "Night", night_bounds))
    # It starts in the time that an own shift with these bounds would take over.
    foreign = Shift(day, _window(second_facility, "Morning", next_bounds))
    assert _utc(get_time_range(*_args(foreign)))[0] == change < nominal_end

    for windows in (None, _active(facility)):
        assert _utc(get_time_range(*_args(night), time_filters=windows)) == (night_start, nominal_end)
    assert current_shift(facility, now=nominal_end - TICK) == night
    # Either shift runs in its own facility at that moment.
    assert current_shift(second_facility, now=nominal_end - TICK) == foreign


@pytest.mark.parametrize("inactive", ["night", "following"])
@pytest.mark.parametrize("example", EXAMPLES)
def test_an_inactive_shift_neither_gives_nor_takes_contested_time(facility, example, inactive):
    _day, *_, night_start, change, nominal_end, next_end, _label = EXAMPLES[example]
    night, following = _pair(facility, example)
    switched_off = (night if inactive == "night" else following).time_filter
    switched_off.is_active = False
    switched_off.save(update_fields=["is_active"])

    # A given list may contain the inactive shift, for example in a preview.
    for windows in (None, _active(facility), [night.time_filter, following.time_filter]):
        assert _utc(get_time_range(*_args(night), time_filters=windows)) == (night_start, nominal_end)
        assert _utc(get_time_range(*_args(following), time_filters=windows)) == (change, next_end)
