"""The deadline of a handover note whose shift contains a shorter one (Refs #3355).

A note can be changed until the following shift ends. A shift that lies within
the own one does not follow it: it starts no earlier and ends no later, on the
UTC axis of that day. Its people work alongside, they do not take over. The
deadline is then the one that would apply without that shift. Everything else
keeps its deadline, and ``next_shift`` itself still names the shorter shift.
"""

from datetime import UTC, date, datetime, time, timedelta
from itertools import permutations
from unittest.mock import patch
from uuid import UUID

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse

from core.models import ShiftHandoverNote, TimeFilter
from core.services.case.handover_note import (
    Shift,
    build_handover_note_context,
    decrypt_note,
    editable_until,
    next_shift,
    save_note,
    shift_window,
)
from core.services.file_vault import encrypt_field

DAY = date(2026, 6, 22)
SPRING_EVE = date(2026, 3, 28)  # Berlin skips 02:00-02:59 in the night after it
AUTUMN_EVE = date(2026, 10, 24)  # Berlin repeats 02:00-02:59 in the night after it
TICK = timedelta(microseconds=1)

pytestmark = pytest.mark.django_db


def _utc(*parts):
    return datetime(*parts, tzinfo=UTC)


def _shifts(facility, **windows):
    return {
        label: TimeFilter.objects.create(
            facility=facility, label=label, start_time=time(*start), end_time=time(*end), sort_order=order
        )
        for order, (label, (start, end)) in enumerate(windows.items())
    }


def _bounds(shift, time_filters=None):
    return tuple(moment.astimezone(UTC) for moment in shift_window(shift, time_filters=time_filters))


PLAIN = {"Early": ((6,), (14,)), "Late": ((14,), (22,)), "Night": ((22,), (6,))}
DAY_SHIFT = {"Day": ((8,), (20,))}
NIGHT_SHIFT = {"Night": ((20,), (8,))}


@pytest.mark.parametrize(
    ("windows", "day", "deadline"),
    [
        # The example of the decision: no other shift, so the next day shift.
        pytest.param(DAY_SHIFT | {"Short": ((10,), (14,))}, DAY, _utc(2026, 6, 23, 18), id="day"),
        pytest.param(
            DAY_SHIFT | {"First": ((9,), (11,)), "Second": ((12,), (14,))}, DAY, _utc(2026, 6, 23, 18), id="two inside"
        ),
        # Ending together is not taking over.
        pytest.param(DAY_SHIFT | {"Rest": ((10,), (20,))}, DAY, _utc(2026, 6, 23, 18), id="same end"),
        # Every other shift lies inside: the own one of the next day follows, never an empty one.
        pytest.param(
            DAY_SHIFT
            | {"Morning": ((8,), (12,)), "Short": ((10,), (14,)), "Rest": ((12,), (20,)), "Twin": ((8,), (20,))},
            DAY,
            _utc(2026, 6, 23, 18),
            id="all others inside",
        ),
        pytest.param(NIGHT_SHIFT | {"Short": ((23,), (3,))}, DAY, _utc(2026, 6, 24, 6), id="over midnight"),
        pytest.param(NIGHT_SHIFT | {"Short": ((1,), (5,))}, DAY, _utc(2026, 6, 24, 6), id="after midnight"),
        # A window of 30 minutes in the hour that the clock skips or repeats on the change days.
        pytest.param(NIGHT_SHIFT | {"Gap": ((2, 15), (2, 45))}, DAY, _utc(2026, 6, 24, 6), id="in the change hour"),
        # In spring it moves to 03:15-03:45 summer time, still inside the night.
        pytest.param(
            NIGHT_SHIFT | {"Gap": ((2, 15), (2, 45))}, SPRING_EVE, _utc(2026, 3, 30, 6), id="in the change hour, spring"
        ),
        pytest.param(
            NIGHT_SHIFT | {"Gap": ((2, 15), (2, 45))},
            AUTUMN_EVE,
            _utc(2026, 10, 26, 7),
            id="in the change hour, autumn",
        ),
        pytest.param(NIGHT_SHIFT | {"Short": ((1,), (5,))}, SPRING_EVE, _utc(2026, 3, 30, 6), id="spring"),
        pytest.param(NIGHT_SHIFT | {"Short": ((1,), (5,))}, AUTUMN_EVE, _utc(2026, 10, 26, 7), id="autumn"),
        # Both end in the repeated hour, each at the second occurrence.
        pytest.param(
            {"Night": ((20,), (2, 45)), "Short": ((22,), (2, 15))},
            AUTUMN_EVE,
            _utc(2026, 10, 26, 1, 45),
            id="autumn, ends in the repeated hour",
        ),
        # On the clock 03:10 is after 02:45, but the skipped end moves to 03:45 summer time.
        pytest.param(
            {"Night": ((20,), (2, 45)), "Short": ((1, 30), (3, 10))},
            SPRING_EVE,
            _utc(2026, 3, 30, 0, 45),
            id="spring, inside on this day only",
        ),
    ],
)
def test_a_shift_inside_the_own_one_does_not_follow_it(facility, staff_user, windows, day, deadline):
    created = _shifts(facility, **windows)
    noted = next(iter(windows))
    shift = Shift(day, created[noted])
    start, end = _bounds(shift)
    # The shift that starts next still lies inside: ``next_shift`` names it as before.
    following_start, following_end = _bounds(next_shift(facility, shift))
    assert start <= following_start and following_end <= end
    # The same deadline as without the shorter shifts.
    assert editable_until(facility, shift, time_filters=[created[noted]]).astimezone(UTC) == deadline

    note = save_note(facility, shift, staff_user, "First", now=start)

    assert (note.window_end.astimezone(UTC), note.editable_until.astimezone(UTC)) == (end, deadline)
    save_note(facility, shift, staff_user, "Second", now=deadline - TICK)
    with pytest.raises(ValidationError, match="abgeschlossen"):
        save_note(facility, shift, staff_user, "Third", now=deadline)
    assert decrypt_note(ShiftHandoverNote.objects.get()) == "Second"


# ``sort_order`` and key of the own shift and of the other one; the key decides between equal numbers.
ORDERS = {
    "own first": ((0, 2), (1, 1)),
    "other first": ((1, 1), (0, 2)),
    "same number, own key first": ((0, 1), (0, 2)),
    "same number, other key first": ((0, 2), (0, 1)),
}


@pytest.mark.parametrize("order", ORDERS)
@pytest.mark.parametrize(
    ("own", "other", "deadline"),
    [
        (((8,), (20,)), ((8,), (12,)), _utc(2026, 6, 23, 18)),
        (((8,), (20,)), ((8,), (20,)), _utc(2026, 6, 23, 18)),
        (((20,), (8,)), ((20,), (23,)), _utc(2026, 6, 24, 6)),
    ],
    ids=["same start", "same window", "same start, night"],
)
def test_a_shift_with_the_same_start_never_sets_the_deadline(facility, staff_user, own, other, deadline, order):
    """Both start together on the next day again, and there the order decides which one follows."""
    own, other = (
        TimeFilter.objects.create(
            pk=UUID(int=key),
            facility=facility,
            label=label,
            start_time=time(*start),
            end_time=time(*end),
            sort_order=number,
        )
        for label, (start, end), (number, key) in zip(("Own", "Other"), (own, other), ORDERS[order], strict=True)
    )

    for noted in (own, other) if own.end_time == other.end_time else (own,):
        shift = Shift(DAY, noted)
        note = save_note(facility, shift, staff_user, "First", now=shift_window(shift)[0])
        assert note.editable_until.astimezone(UTC) == deadline
        # ``next_shift`` itself goes by the order as before.
        assert next_shift(facility, shift) == Shift(DAY + timedelta(days=1), other if "other" in order else own)


# The own shift comes first; next to the windows stand the ones that lie inside it on a regular day.
COMPARED = {
    "same start": (DAY_SHIFT | {"Short": ((8,), (12,))}, {"Short"}),
    "same start, night": (NIGHT_SHIFT | {"Short": ((20,), (23,))}, {"Short"}),
    "same end": (DAY_SHIFT | {"Rest": ((12,), (20,))}, {"Rest"}),
    "same window": (DAY_SHIFT | {"Twin": ((8,), (20,))}, {"Twin"}),
    "several, no other shift": (
        DAY_SHIFT | {"Morning": ((8,), (12,)), "Short": ((10,), (14,)), "Rest": ((12,), (20,)), "Twin": ((8,), (20,))},
        {"Morning", "Short", "Rest", "Twin"},
    ),
    "several, other shifts": (PLAIN | {"Short": ((6,), (10,)), "Middle": ((8,), (12,))}, {"Short", "Middle"}),
    "over midnight": (
        NIGHT_SHIFT | {"Day": ((8,), (20,)), "First": ((20,), (23,)), "Last": ((1,), (5,))},
        {"First", "Last"},
    ),
    "over midnight, ends in the change hour": (
        {"Night": ((20,), (2, 45)), "First": ((20,), (2, 15)), "Early": ((2, 45), (9,))},
        {"First"},
    ),
    # The other long shift starts with the own one and is not inside: between these two the order still decides.
    "same start as a longer one": (
        {"Day": ((8,), (16,)), "Long": ((8,), (18,)), "Short": ((8,), (12,))},
        {"Short"},
    ),
    # Inside on 29 March only, where 02:30 moves to 03:30. On every other day it starts first.
    "starts before the own one on the clock": ({"Day": ((3,), (21,)), "Short": ((2, 30), (8,))}, set()),
    # The gap holds no time on 29 March. Then it lies nowhere, and the rule leaves that day alone.
    "no time on the change day": ({"Morning": ((2, 45), (9,)), "Gap": ((2, 45), (3, 15))}, {"Gap"}),
}


@pytest.mark.parametrize(
    "day",
    [DAY, *(eve + timedelta(days=days) for eve in (SPRING_EVE, AUTUMN_EVE) for days in (-1, 0, 1))],
    ids=str,
)
@pytest.mark.parametrize(("windows", "inside"), COMPARED.values(), ids=COMPARED)
def test_the_deadline_is_the_one_without_the_shifts_inside(windows, inside, day):
    """In every order of the shifts, so neither ``sort_order`` nor the random key matters."""
    created = [
        TimeFilter(label=label, start_time=time(*start), end_time=time(*end)) for label, (start, end) in windows.items()
    ]
    shift = Shift(day, created[0])

    for ordered in permutations(created):
        start, end = _bounds(shift, ordered)
        occurrences = {
            other.label: [_bounds(Shift(day + timedelta(days=days), other), ordered) for days in range(2)]
            for other in created[1:]
        }
        found = {
            label
            for label, bounds in occurrences.items()
            if any(start <= first < last <= end for first, last in bounds)
        }
        assert found == inside or day != DAY
        rest = [time_filter for time_filter in ordered if time_filter.label not in found]
        expected = shift_window(next_shift(None, shift, time_filters=rest), time_filters=rest)[1]

        assert editable_until(None, shift, time_filters=ordered) == expected, [str(item) for item in ordered]


@pytest.mark.parametrize(
    ("windows", "noted", "day", "deadline"),
    [
        pytest.param(PLAIN, "Early", DAY, _utc(2026, 6, 22, 20), id="next shift the same day"),
        pytest.param(PLAIN, "Late", DAY, _utc(2026, 6, 23, 4), id="next shift ends after midnight"),
        pytest.param(PLAIN, "Night", DAY, _utc(2026, 6, 23, 12), id="over midnight"),
        pytest.param(PLAIN, "Late", SPRING_EVE, _utc(2026, 3, 29, 4), id="spring, next shift over the change"),
        pytest.param(PLAIN, "Night", SPRING_EVE, _utc(2026, 3, 29, 12), id="spring, own shift over the change"),
        pytest.param(PLAIN, "Late", AUTUMN_EVE, _utc(2026, 10, 25, 5), id="autumn, next shift over the change"),
        pytest.param(PLAIN, "Night", AUTUMN_EVE, _utc(2026, 10, 25, 13), id="autumn, own shift over the change"),
        pytest.param({"Only": ((8,), (20,))}, "Only", DAY, _utc(2026, 6, 23, 18), id="single shift"),
        pytest.param(
            {"Early": ((8,), (16,)), "Middle": ((12,), (20,))}, "Early", DAY, _utc(2026, 6, 22, 18), id="overlap"
        ),
        # Starts before the own one on the next day and ends while that one runs.
        pytest.param(
            {"Day": ((8,), (20,)), "Before": ((6,), (12,))}, "Day", DAY, _utc(2026, 6, 23, 10), id="starts before"
        ),
        # The short shift itself is followed by the next one that starts.
        pytest.param(
            {"Day": ((8,), (20,)), "Short": ((10,), (14,))}, "Short", DAY, _utc(2026, 6, 23, 18), id="the short shift"
        ),
        # 02:45-03:15 holds no time on the spring change day (user guide). Such a window
        # lies nowhere, never follows, and a note for it keeps the deadline it had.
        pytest.param(
            NIGHT_SHIFT | {"Gap": ((2, 45), (3, 15))},
            "Night",
            SPRING_EVE,
            _utc(2026, 3, 30, 6),
            id="spring, window without time",
        ),
        pytest.param(
            NIGHT_SHIFT | {"Gap": ((2, 45), (3, 15))}, "Gap", date(2026, 3, 29), _utc(2026, 3, 30, 6), id="no own time"
        ),
    ],
)
def test_without_a_shift_inside_the_end_of_the_following_one_counts(facility, windows, noted, day, deadline):
    shift = Shift(day, _shifts(facility, **windows)[noted])

    assert editable_until(facility, shift).astimezone(UTC) == deadline
    assert editable_until(facility, shift) == shift_window(next_shift(facility, shift))[1]


@pytest.mark.parametrize(
    ("day", "deadline"),
    [
        (DAY, _utc(2026, 6, 23, 22) - TICK),
        (SPRING_EVE, _utc(2026, 3, 29, 22) - TICK),
        (AUTUMN_EVE, _utc(2026, 10, 25, 23) - TICK),
    ],
    ids=["regular", "spring", "autumn"],
)
def test_without_shifts_the_following_day_counts(facility, day, deadline):
    assert editable_until(facility, Shift(day, None)).astimezone(UTC) == deadline


def test_the_page_names_the_deadline(client, facility, staff_user):
    created = _shifts(facility, **DAY_SHIFT, Short=((10,), (14,)))
    shift = Shift(DAY, created["Day"])
    client.force_login(staff_user)

    with patch("django.utils.timezone.now", return_value=_utc(2026, 6, 22, 13)):
        block = build_handover_note_context(facility, staff_user, shift)["blocks"][-1]
        html = client.get(reverse("core:handover")).content.decode()

    assert (block.shift, block.editable, block.editable_until) == (shift, True, _utc(2026, 6, 23, 18))
    assert "Bearbeitung bis 23. Juni 2026, 20:00" in html


def test_a_deadline_that_is_already_stored_stays(facility, staff_user):
    """Notes from before this rule closed with the short shift, and none of them moves."""
    shift = Shift(DAY, _shifts(facility, **DAY_SHIFT, Short=((10,), (14,)))["Day"])
    start, end = shift_window(shift)
    closed_at = _utc(2026, 6, 22, 12)
    ShiftHandoverNote.objects.create(
        facility=facility,
        shift_date=DAY,
        time_filter=shift.time_filter,
        note=encrypt_field("Stored"),
        window_start=start,
        window_end=end,
        editable_until=closed_at,
    )

    save_note(facility, shift, staff_user, "Changed", now=closed_at - TICK)
    with pytest.raises(ValidationError, match="abgeschlossen"):
        save_note(facility, shift, staff_user, "Too late", now=closed_at)

    note = ShiftHandoverNote.objects.get()
    assert (decrypt_note(note), note.editable_until) == ("Changed", closed_at)
