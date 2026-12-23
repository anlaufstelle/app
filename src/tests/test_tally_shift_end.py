"""Tally entries at the end of a shift and with markers outside the calendar (Refs #3354)."""

from datetime import UTC, datetime, time, timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.db import transaction
from django.urls import reverse

from core.models import DocumentType, DocumentTypeField, Event, FieldTemplate, TimeFilter
from core.services.dynamic_protection import lock_dynamic_protection
from core.services.events import current_tally_context
from tests._lock_cycle_helpers import Session, run_sessions
from tests._tally_helpers import post_tally

# Valid ISO times, but at least one of them has no counterpart in UTC.
OVERFLOWING = [
    ("0001-01-01T00:00:00+01:00", "2026-06-22T16:00:00+02:00"),
    ("2026-06-22T08:00:00+02:00", "9999-12-31T23:59:59-01:00"),
]


@pytest.fixture
def tally_type(facility):
    return DocumentType.objects.create(facility=facility, name="Direkt", tally_enabled=True)


def _markers(start, end):
    return {"tally_window_start": start, "tally_window_end": end}


@pytest.mark.django_db
@pytest.mark.parametrize(("start", "end"), OVERFLOWING, ids=["start", "end"])
def test_overflowing_markers_are_refused_without_an_entry(client, facility, staff_user, tally_type, start, end):
    client.force_login(staff_user)
    params = {"document_type": str(tally_type.pk), **_markers(start, end)}

    opened = client.get(reverse("core:tally_increment"), params, HTTP_HX_REQUEST="true")
    saved = post_tally(client, params, HTTP_HX_REQUEST="true")
    replayed = post_tally(client, params, HTTP_ACCEPT="application/json")

    assert [response.status_code for response in (opened, saved, replayed)] == [400] * 3
    assert "Anonyme Kontakte im aktuellen Zeitfenster" in saved.content.decode()
    assert not Event.objects.filter(facility=facility).exists()


@pytest.mark.django_db
@pytest.mark.parametrize(("start", "end"), OVERFLOWING, ids=["start", "end"])
def test_undo_answers_despite_overflowing_markers(client, facility, staff_user, tally_type, start, end):
    client.force_login(staff_user)
    entry = post_tally(client, {"document_type": str(tally_type.pk)}, HTTP_HX_REQUEST="true")

    undone = client.post(
        reverse("core:tally_undo"),
        {"token": entry.context["tally_undo_token"], **_markers(start, end)},
        HTTP_HX_REQUEST="true",
    )

    assert undone.status_code == 200
    assert undone.context["row"]["count"] == 0
    assert Event.objects.get(facility=facility).is_deleted


@pytest.mark.postgres
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("next_shift", [True, False], ids=["next-shift", "no-next-shift"])
def test_counter_and_entry_agree_when_saving_waits_past_the_shift_end(
    client, facility, staff_user, tally_type, next_shift
):
    """Another connection holds the configuration lock until the shift is over."""
    early = TimeFilter.objects.create(facility=facility, label="Früh", start_time=time(8), end_time=time(16))
    if next_shift:
        TimeFilter.objects.create(facility=facility, label="Spät", start_time=time(16), end_time=time(22))
    before_end = datetime(2026, 6, 22, 13, 59, 59, tzinfo=UTC)
    after_end = datetime(2026, 6, 22, 14, 0, 1, tzinfo=UTC)
    clock = {"now": before_end}
    client.force_login(staff_user)

    def configure():
        with transaction.atomic():
            lock_dynamic_protection(facility.pk, exclusive=True)
            clock["now"] = after_end

    with patch("django.utils.timezone.now", side_effect=lambda: clock["now"]):
        context = current_tally_context(facility)
        params = {
            "document_type": str(tally_type.pk),
            "date": "2026-06-22",
            "time_filter": str(early.pk),
            **_markers(context.window_start.isoformat(), context.window_end.isoformat()),
        }
        response = run_sessions(
            Session("configuration", configure, park_after=lambda sql, _params: "pg_advisory_xact_lock(2525" in sql),
            Session("tally", lambda: post_tally(client, params, HTTP_HX_REQUEST="true")),
        )["tally"]

    assert clock["now"] == after_end
    entries = list(Event.objects.filter(facility=facility))
    if response.status_code == 400:
        assert not entries
        return
    assert response.status_code == 200
    summary = response.context["tally_summary"]
    counted = [entry for entry in entries if summary["window_start"] <= entry.occurred_at < summary["window_end"]]
    assert len(entries) == 1
    assert (response.context["row"]["count"], summary["tally_total"]) == (len(counted), len(counted)) == (1, 1)


@pytest.fixture
def midnight():
    """Midnight passes right after the running shift was determined; ``then`` is the instant before."""
    then = datetime(2026, 6, 22, 21, 59, 59, tzinfo=UTC)
    clock = {"now": then}

    def determine(*args, **kwargs):
        context = current_tally_context(*args, **kwargs)
        clock["now"] = then + timedelta(seconds=2)
        return context

    with (
        patch("django.utils.timezone.now", side_effect=lambda: clock["now"]),
        patch("core.views.events.current_tally_context", determine),
    ):
        yield SimpleNamespace(then=then, clock=clock)


@pytest.mark.django_db
def test_the_day_is_checked_at_the_instant_of_the_entry(client, facility, staff_user, tally_type, midnight):
    client.force_login(staff_user)
    params = {"document_type": str(tally_type.pk), "date": "2026-06-22", "time_filter": "all"}

    response = post_tally(client, params, HTTP_HX_REQUEST="true")

    assert response.status_code == 200
    assert response.context["row"]["count"] == 1
    assert Event.objects.get(facility=facility).occurred_at == midnight.then


@pytest.mark.django_db
def test_undo_answers_for_one_instant(client, facility, staff_user, tally_type, midnight):
    """The answer counts the day of the page, so it also keeps the way back to the page."""
    client.force_login(staff_user)
    page = {"date": "2026-06-22", "time_filter": "all", "next": reverse("core:home")}
    entry = post_tally(client, {"document_type": str(tally_type.pk), **page}, HTTP_HX_REQUEST="true")
    midnight.clock["now"] = midnight.then

    undone = client.post(
        reverse("core:tally_undo"), {"token": entry.context["tally_undo_token"], **page}, HTTP_HX_REQUEST="true"
    )

    assert undone.status_code == 200
    assert undone.context["tally_filter_state"]["date"] == "2026-06-22"
    assert undone.context["row"]["count"] == 0
    assert undone.context["tally_next"] == reverse("core:home")


@pytest.fixture
def value_type(facility, tally_type):
    """A type that needs a value, so it opens the form."""
    field = FieldTemplate.objects.create(
        facility=facility, name="Anzahl", field_type=FieldTemplate.FieldType.NUMBER, is_required=True
    )
    DocumentTypeField.objects.create(document_type=tally_type, field_template=field, sort_order=0)
    return tally_type


@pytest.mark.django_db
def test_the_value_form_opens_for_one_instant(client, staff_user, value_type, midnight):
    client.force_login(staff_user)
    page = {"document_type": str(value_type.pk), "date": "2026-06-22", "time_filter": "all"}

    opened = client.get(reverse("core:tally_increment"), page, HTTP_HX_REQUEST="true")

    assert midnight.clock["now"] > midnight.then
    assert opened.status_code == 200
    assert opened.context["tally_filter_state"]["date"] == "2026-06-22"


@pytest.mark.django_db
def test_cancelling_the_value_form_answers_for_one_instant(client, staff_user, value_type, midnight):
    """The answer shows the counter of the old day, so it also keeps the way back to the page."""
    client.force_login(staff_user)
    page = {"document_type": str(value_type.pk), "date": "2026-06-22", "time_filter": "all"}

    closed = client.get(
        reverse("core:tally_increment"),
        {**page, "cancel": "1", "next": reverse("core:home")},
        HTTP_HX_REQUEST="true",
    )

    assert midnight.clock["now"] > midnight.then
    assert closed.status_code == 200
    assert closed.context["tally_filter_state"]["date"] == "2026-06-22"
    assert closed.context["tally_next"] == reverse("core:home")
