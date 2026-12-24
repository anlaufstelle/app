"""A period whose end lies before its start never opens the unfiltered list (Refs #3354).

No record lies in such a period: the list is empty and keeps showing both days, as the
activity list and the audit log did before. The period cannot be saved as a filter.
"""

import re
from datetime import date, datetime, time, timedelta
from urllib.parse import parse_qs, urlencode, urlsplit
from zoneinfo import ZoneInfo

import pytest
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone

from core.models import Activity, AuditLog, Event, KnowledgeArticle, TimeFilter
from core.services.knowledge import save_article
from core.services.list_columns import save_columns
from core.services.list_periods import resolve_list_period
from core.services.saved_list_filters import make_definition, restore_definition

pytestmark = pytest.mark.django_db

BERLIN = ZoneInfo("Europe/Berlin")
START, END = "2026-06-21", "2026-06-20"
REVERSED = {"date_from": START, "date_to": END}
REVERSED_CONTACT = {"e.date_from": START, "e.date_to": END}


def _records(facility, user, person, document_type):
    """One contact and one activity on each side of the reversed days and on both of them."""
    for day in (19, 20, 21, 22):
        moment = datetime(2026, 6, day, 12, tzinfo=BERLIN)
        Event.objects.create(facility=facility, client=person, document_type=document_type, occurred_at=moment)
        Activity.objects.create(
            facility=facility,
            actor=user,
            verb=Activity.Verb.UPDATED,
            target_type=ContentType.objects.get_for_model(person),
            target_id=person.pk,
            occurred_at=moment,
        )


@pytest.mark.parametrize("with_shift", [False, True], ids=["whole-day", "shift"])
@pytest.mark.parametrize("extra", [{}, {"day_window": "1"}, {"range": "this_month"}], ids=["plain", "day", "preset"])
@pytest.mark.parametrize(("route", "rows"), [("event_list", "events"), ("activity_list", "page")])
def test_reversed_days_open_an_empty_list_that_names_them(
    client, facility, staff_user, client_identified, doc_type_contact, route, rows, extra, with_shift
):
    _records(facility, staff_user, client_identified, doc_type_contact)
    params = {**REVERSED, **extra}
    if with_shift:
        shift = TimeFilter.objects.create(facility=facility, label="Tag", start_time=time(8), end_time=time(16))
        params["time_filter"] = str(shift.pk)
    client.force_login(staff_user)

    response = client.get(reverse(f"core:{route}"), params)

    assert response.status_code == 200
    assert list(response.context[rows]) == []
    assert {key: response.context["filters"].get(key) for key in REVERSED} == REVERSED
    period = next(chip for chip in response.context["active_filters"] if chip["key"] == "period")
    assert len(client.get(period["remove_url"]).context[rows]) == 4


def test_one_day_is_no_reversed_period(client, facility, staff_user, client_identified, doc_type_contact):
    _records(facility, staff_user, client_identified, doc_type_contact)
    client.force_login(staff_user)

    response = client.get(reverse("core:event_list"), {"date_from": START, "date_to": START})

    assert [event.occurred_at.astimezone(BERLIN).date() for event in response.context["events"]] == [date(2026, 6, 21)]


def test_reversed_days_open_an_empty_editorial_list(client, facility, lead_user):
    values = {"artikel-kategorie": "ablaeufe", "artikel-inhalt": "Text", "artikel-titel": "Anleitung"}
    article = save_article(facility, lead_user, values)
    assert KnowledgeArticle.objects.for_facility(facility).filter(pk=article.pk).exists()
    client.force_login(lead_user)
    url = reverse("core:knowledge_editorial")

    response = client.get(url, REVERSED)

    assert list(response.context["page"]) == []
    assert {key: response.context["editorial_filters"].get(key) for key in REVERSED} == REVERSED
    assert list(client.get(url).context["page"]) == [article]


@pytest.mark.parametrize("negative", [{}, {"e.not": "1"}], ids=["with-contact", "without-contact"])
@pytest.mark.parametrize(("kind", "related"), [("clients", "client"), ("cases", "case")])
def test_reversed_contact_days_open_an_empty_person_and_case_list(
    client, facility, staff_user, case_open, kind, related, negative
):
    """Without a contact in the period would be true for everyone, so the negation stays empty too."""
    client.force_login(staff_user)
    url = reverse(f"core:{related}_list")
    assert len(client.get(url).context[kind]) == 1

    response = client.get(url, {**REVERSED_CONTACT, **negative})

    assert list(response.context[kind]) == []
    chips = {chip["key"] for chip in response.context["active_filters"]}
    assert {"e.date_from", "e.date_to"} <= chips


REVERSED_DAYS = "Das Bis-Datum liegt vor dem Von-Datum."
LISTS = [
    ("clients", "client", "own:base:age", "Keine Person gefunden.", "Keine Personen gefunden"),
    ("cases", "case", "own:base:status", "Kein Fall gefunden.", "Keine Fälle gefunden"),
]


def _messages(response, related):
    """Text of the status line and of the empty list below it."""
    html = response.content.decode()
    status = re.search(rf'data-testid="{related}-list-status">(.*?)</p>', html, re.S)
    return status[1].strip(), html.replace(status[0], "")


# The page as first opened and the refreshed list carry the same status line (Refs #3354).
LOADS = pytest.mark.parametrize("headers", [{}, {"hx-request": "true"}], ids=["first-load", "refresh"])


@LOADS
@pytest.mark.parametrize("own_columns", [False, True], ids=["default-table", "own-columns"])
@pytest.mark.parametrize("negative", [{}, {"e.not": "1"}], ids=["with-contact", "without-contact"])
@pytest.mark.parametrize(("kind", "related", "column", "spoken", "shown"), LISTS, ids=["clients", "cases"])
def test_reversed_contact_days_say_why_the_person_and_case_list_is_empty(
    client, facility, staff_user, case_open, kind, related, column, spoken, shown, negative, own_columns, headers
):
    """The words of the activity list, in the status line and in the list itself."""
    if own_columns:
        save_columns(facility, staff_user, kind, [column], preference_id=None, revision=0)
        shown = "Keine Einträge gefunden."
    client.force_login(staff_user)

    status, body = _messages(
        client.get(reverse(f"core:{related}_list"), {**REVERSED_CONTACT, **negative}, headers=headers),
        related,
    )

    assert status == REVERSED_DAYS
    assert body.count(REVERSED_DAYS) == 1
    assert shown not in body
    assert spoken not in body


@LOADS
@pytest.mark.parametrize("own_columns", [False, True], ids=["default-table", "own-columns"])
@pytest.mark.parametrize(("kind", "related", "column", "spoken", "shown"), LISTS, ids=["clients", "cases"])
def test_a_list_that_is_empty_for_another_reason_keeps_its_message(
    client, facility, staff_user, case_open, kind, related, column, spoken, shown, own_columns, headers
):
    if own_columns:
        save_columns(facility, staff_user, kind, [column], preference_id=None, revision=0)
        shown = "Keine Einträge gefunden."
    client.force_login(staff_user)
    ordered = {"e.date_from": END, "e.date_to": START}

    status, body = _messages(client.get(reverse(f"core:{related}_list"), ordered, headers=headers), related)

    assert status == spoken
    assert shown in body
    assert REVERSED_DAYS not in body


SAVED = [
    ("events", "event_list", REVERSED),
    ("activities", "activity_list", REVERSED),
    ("knowledge", "knowledge_editorial", REVERSED),
    ("clients", "client_list", REVERSED_CONTACT),
    ("cases", "case_list", REVERSED_CONTACT),
]


@pytest.mark.parametrize(("kind", "route", "params"), SAVED, ids=[row[0] for row in SAVED])
def test_reversed_days_are_not_saved(client, facility, lead_user, kind, route, params):
    """Saving is refused with the message of the other unusable filters; the way back keeps the days."""
    with pytest.raises(ValidationError, match="Dieser Filter muss angepasst werden."):
        make_definition(kind, params, facility, lead_user)
    assert not restore_definition({"version": 1, "params": params, "fields": []}, kind, facility, lead_user)[1]
    client.force_login(lead_user)

    response = client.get(reverse("core:saved_filter_create", kwargs={"list_kind": kind}) + "?" + urlencode(params))

    assert response.context["error"] == "Dieser Filter muss angepasst werden."
    back = urlsplit(response.context["back_url"])
    assert back.path == reverse(f"core:{route}")
    assert {key: values[0] for key, values in parse_qs(back.query).items()} == params


def test_the_audit_log_stays_empty_and_does_not_save_reversed_days_either(client, facility, admin_user):
    client.force_login(admin_user)
    day = timezone.localdate()
    url = reverse("core:audit_log")
    AuditLog.objects.create(facility=facility, user=admin_user, action=AuditLog.Action.EXPORT)
    assert list(client.get(url, {"date_from": day, "date_to": day}).context["page_obj"])

    reversed_days = {"date_from": day.isoformat(), "date_to": (day - timedelta(days=1)).isoformat()}

    assert list(client.get(url, reversed_days).context["page_obj"]) == []
    with pytest.raises(ValidationError, match="Dieser Filter muss angepasst werden."):
        make_definition("audit", reversed_days, facility, admin_user)


@pytest.mark.parametrize("unusable", ["2026-02-30", "0001-01-01", "bogus"])
def test_an_unusable_day_is_still_left_out(unusable):
    assert resolve_list_period({"date_from": unusable, "date_to": END}) == {"date_to": END}
    assert resolve_list_period({"date_from": START, "date_to": unusable}) == {"date_from": START}
