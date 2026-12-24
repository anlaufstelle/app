"""A link that names a shift which is gone says so and shows the whole day (Refs #3344)."""

from datetime import datetime, time
from uuid import uuid4

import pytest
from django.urls import reverse
from django.utils import timezone, translation

from core.models import Event, PersonalListColumns, TimeFilter

pytestmark = pytest.mark.django_db

NOTICE = "Die Schicht aus dem Link gibt es nicht mehr. Angezeigt wird der ganze Tag."
DAY = "2026-10-20"
WHOLE_DAY = {"day_window": "1", "date_from": DAY, "date_to": DAY}
PERIOD = {"date_from": "2026-10-19", "date_to": "2026-10-21"}
PERIOD_NOTICE = "Die Schicht aus dem Link gibt es nicht mehr. Die Liste ist nicht nach Schicht gefiltert."


@pytest.fixture
def shift(facility):
    return TimeFilter.objects.create(facility=facility, label="Early", start_time=time(8), end_time=time(16))


@pytest.fixture
def events(facility, staff_user, doc_type_contact):
    """One contact inside and one outside the shift of the same day."""
    return {
        Event.objects.create(
            facility=facility,
            document_type=doc_type_contact,
            occurred_at=timezone.make_aware(datetime(2026, 10, 20, hour)),
            created_by=staff_user,
            is_anonymous=True,
        ).pk
        for hour in (9, 19)
    }


def _gone(shift, second_facility, reason):
    """The value of a link whose shift is gone for this facility."""
    if reason == "deactivated":
        TimeFilter.objects.filter(pk=shift.pk).update(is_active=False)
    elif reason == "foreign":
        return str(
            TimeFilter.objects.create(
                facility=second_facility, label="Foreign", start_time=time(8), end_time=time(16)
            ).pk
        )
    elif reason == "deleted":
        value = str(shift.pk)
        shift.delete()
        return value
    return str(shift.pk)


def _event_ids(response):
    return {event.pk for event in response.context["events"]}


def _feed_ids(response):
    return {item["object"].pk for item in response.context["feed_items"] if item["type"] == "event"}


GONE = pytest.mark.parametrize("reason", ["deactivated", "foreign", "deleted"])


@GONE
@pytest.mark.parametrize("own_columns", [False, True], ids=["feed", "own columns"])
def test_event_list_names_the_missing_shift(
    client, facility, staff_user, second_facility, shift, events, reason, own_columns
):
    if own_columns:
        PersonalListColumns.objects.create(
            facility=facility, owner=staff_user, list_kind="events", columns=["event:base:occurred_at"]
        )
    client.force_login(staff_user)

    response = client.get(
        reverse("core:event_list"), {**WHOLE_DAY, "time_filter": _gone(shift, second_facility, reason)}
    )

    assert response.content.decode().count(NOTICE) == 1
    assert _event_ids(response) == events
    assert b"Foreign" not in response.content


@pytest.mark.parametrize("dates", [PERIOD, {}], ids=["period", "no date"])
@pytest.mark.parametrize("reason", ["foreign", "deleted", "unreadable"])
def test_event_list_names_the_missing_shift_of_a_period(
    client, staff_user, second_facility, shift, events, reason, dates
):
    """Outside the single day the list shows every time of the period, or of all days (Refs #3344)."""
    value = "not-a-shift" if reason == "unreadable" else _gone(shift, second_facility, reason)
    client.force_login(staff_user)

    response = client.get(reverse("core:event_list"), {**dates, "time_filter": value})

    assert response.content.decode().count(PERIOD_NOTICE) == 1
    assert NOTICE not in response.content.decode()
    assert _event_ids(response) == events


def test_a_period_still_applies_a_deactivated_shift_without_a_notice(
    client, staff_user, second_facility, shift, events
):
    """Outside the single day a deactivated shift stays a choice of the filter, and its chip names it."""
    client.force_login(staff_user)

    response = client.get(
        reverse("core:event_list"), {**PERIOD, "time_filter": _gone(shift, second_facility, "deactivated")}
    )

    assert NOTICE not in response.content.decode()
    assert PERIOD_NOTICE not in response.content.decode()
    assert len(_event_ids(response)) == 1
    assert "Schicht: Early" in [chip["text"] for chip in response.context["active_filters"]]


@pytest.mark.parametrize(("choice", "count"), [("shift", 1), ("all", 2), ("", 2), (None, 2)])
@pytest.mark.parametrize("route", ["event_list", "zeitstrom"])
def test_no_notice_for_a_valid_shift_the_whole_day_or_no_choice(
    client, staff_user, shift, events, route, choice, count
):
    params = dict(WHOLE_DAY if route == "event_list" else {"date": DAY})
    if choice is not None:
        # A link may spell the identifier in capitals.
        params["time_filter"] = str(shift.pk).upper() if choice == "shift" else choice
    client.force_login(staff_user)

    response = client.get(reverse(f"core:{route}"), params)

    assert NOTICE not in response.content.decode()
    assert len(_event_ids(response) if route == "event_list" else _feed_ids(response)) == count


@GONE
def test_timeline_names_the_missing_shift(client, staff_user, second_facility, shift, events, reason):
    client.force_login(staff_user)

    response = client.get(
        reverse("core:zeitstrom"), {"date": DAY, "time_filter": _gone(shift, second_facility, reason)}
    )

    assert response.content.decode().count(NOTICE) == 1
    assert _feed_ids(response) == events
    assert b"Foreign" not in response.content


@GONE
@pytest.mark.parametrize("date_param", [{}, {"date": DAY}], ids=["no date", "today"])
def test_timeline_shows_the_whole_day_also_while_another_shift_runs(
    client, facility, staff_user, second_facility, shift, events, reason, date_param, monkeypatch
):
    """The notice promises the whole day, so the running shift is not selected in its place."""
    TimeFilter.objects.create(facility=facility, label="Running", start_time=time(9, 30), end_time=time(17))
    noon = timezone.make_aware(datetime(2026, 10, 20, 12))
    monkeypatch.setattr(timezone, "now", lambda: noon)
    client.force_login(staff_user)

    response = client.get(
        reverse("core:zeitstrom"), {**date_param, "time_filter": _gone(shift, second_facility, reason)}
    )

    assert response.content.decode().count(NOTICE) == 1
    assert response.context["selected_filter"] is None
    assert response.context["zeitstrom_filter_state"]["time_filter"] == "all"
    assert _feed_ids(response) == events


def test_changing_the_timeline_filter_removes_the_notice(client, staff_user, events):
    """The feed refresh replaces the hint slot of the page, which holds the notice."""
    client.force_login(staff_user)
    page = client.get(reverse("core:zeitstrom"), {"date": DAY, "time_filter": str(uuid4())})
    slot = page.content.decode().split('id="zeitstrom-selection-hint-slot"', 1)[1].split('id="zeitstrom-ban', 1)[0]

    refresh = client.get(reverse("core:zeitstrom_feed_partial"), page.context["zeitstrom_filter_state"])

    assert NOTICE in slot
    assert 'id="zeitstrom-selection-hint-slot" hx-swap-oob="outerHTML"' in refresh.content.decode()
    assert NOTICE not in refresh.content.decode()


def test_the_notice_is_translated():
    with translation.override("en"):
        assert translation.gettext(NOTICE) == "The shift from the link no longer exists. The whole day is shown."
        assert (
            translation.gettext(PERIOD_NOTICE)
            == "The shift from the link no longer exists. The list is not filtered by shift."
        )
