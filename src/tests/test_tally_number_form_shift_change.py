"""The open number form of the tally when its shift ends or changes (Refs #3355)."""

import re
from datetime import UTC, datetime, time
from unittest.mock import patch

import pytest
from django.urls import reverse

from core.models import Event, PersonalDashboardLayout, TimeFilter
from tests._tally_helpers import post_tally
from tests.test_tally_number_inline import _number_tally_type
from tests.test_tally_tiles import _parse

# 22 June 2026 in Berlin: 15:59 and 16:01.
BEFORE = datetime(2026, 6, 22, 13, 59, tzinfo=UTC)
AFTER = datetime(2026, 6, 22, 14, 1, tzinfo=UTC)

HTMX = {"HTTP_HX_REQUEST": "true", "HTTP_HX_TARGET": "tally-number-form-slot"}
PAGES = pytest.mark.parametrize("extra", [HTMX, {}], ids=["dialog", "full-page"])


class _Entry:
    """One person opens the form at 15:59, types two numbers and sends them later."""

    def __init__(self, client, facility, user, extra):
        self.client, self.facility, self.extra = client, facility, extra
        self.early = TimeFilter.objects.create(facility=facility, label="Früh", start_time=time(8), end_time=time(16))
        self.late = TimeFilter.objects.create(facility=facility, label="Spät", start_time=time(16), end_time=time(22))
        self.document_type, ausgabe, rueckgabe = _number_tally_type(facility)
        self.typed = {ausgabe.slug: "17", rueckgabe.slug: "4"}
        self.now = BEFORE
        client.force_login(user)

    def _form(self, response):
        """The number form in the answer with its text and fields, if there is one."""
        root = _parse(response.content.decode())
        dialog = root.find_testid(f"tally-inline-row-{self.document_type.pk}")
        if dialog is None:
            return None, {}
        form = dialog.find_testid(f"tally-inline-form-{self.document_type.pk}")
        fields = {
            node.attrs["name"]: node.attrs.get("value", "")
            for node in form.descendants()
            if node.tag == "input" and node.attrs.get("name") not in (None, "csrfmiddlewaretoken")
        }
        return " ".join(dialog.all_text().split()), fields

    def open(self):
        with patch("django.utils.timezone.now", return_value=self.now):
            response = self.client.get(
                reverse("core:tally_increment"), {"document_type": str(self.document_type.pk)}, **self.extra
            )
        assert response.status_code == 200
        self.answer = response
        return self._form(response)

    def send(self, fields):
        fields = dict(fields)
        with patch("django.utils.timezone.now", return_value=self.now):
            response = post_tally(self.client, fields, idempotency_key=fields.pop("idempotency_key"), **self.extra)
        self.answer = response
        return self._form(response)

    def stored(self):
        return [entry.data_json for entry in Event.objects.filter(facility=self.facility)]


def _the_shift_ends(entry):
    entry.now = AFTER
    return "Spät", "16:00", "22:00"


def _the_shift_is_extended(entry):
    TimeFilter.objects.filter(pk=entry.early.pk).update(label="Tag", end_time=time(18))
    return "Tag", "08:00", "18:00"


@pytest.mark.django_db
@PAGES
def test_the_form_names_the_shift_it_counts_for(client, facility, staff_user, extra):
    text, _fields = _Entry(client, facility, staff_user, extra).open()

    assert [part for part in ("Früh", "08:00", "16:00") if part not in text] == []


@pytest.mark.django_db
@PAGES
@pytest.mark.parametrize("change", [_the_shift_ends, _the_shift_is_extended], ids=["shift-ended", "times-changed"])
def test_numbers_typed_for_another_shift_come_back_with_the_running_one(client, facility, staff_user, extra, change):
    """Nothing is counted for a shift the person has not seen; the second send counts once."""
    entry = _Entry(client, facility, staff_user, extra)
    _text, fields = entry.open()
    running = change(entry)

    text, answered = entry.send({**fields, **entry.typed})

    assert entry.stored() == []
    assert {name: answered.get(name) for name in entry.typed} == entry.typed
    assert [part for part in running if part not in text] == []

    entry.send(answered)

    assert [{name: str(value) for name, value in data.items()} for data in entry.stored()] == [entry.typed]


@pytest.mark.django_db
def test_the_form_names_the_whole_day_when_no_shift_runs(client, facility, staff_user):
    entry = _Entry(client, facility, staff_user, HTMX)
    TimeFilter.objects.filter(facility=facility).delete()

    text, _fields = entry.open()

    assert [part for part in ("Ganzer Tag", "22.06.2026", "00:00") if part not in text] == []


@pytest.mark.django_db
@PAGES
def test_only_the_returned_form_says_that_nothing_was_counted(client, facility, staff_user, extra):
    entry = _Entry(client, facility, staff_user, extra)
    notice = f'role="alert"\n           data-testid="tally-shift-changed-{entry.document_type.pk}"'
    _text, fields = entry.open()
    assert "noch nichts gezählt" not in _text
    _the_shift_ends(entry)

    text, _answered = entry.send({**fields, **entry.typed})

    assert "Die Schicht hat sich geändert, es wurde noch nichts gezählt." in text
    assert notice in entry.answer.content.decode()


@pytest.mark.django_db
@PAGES
def test_only_the_returned_form_is_marked_as_not_saved(client, facility, staff_user, extra):
    """Its numbers are the values of the server, so unsaved-input.js could not tell that they were typed."""
    entry = _Entry(client, facility, staff_user, extra)
    _text, fields = entry.open()
    assert "data-unsaved-input" not in entry.answer.content.decode()
    _the_shift_ends(entry)

    entry.send({**fields, **entry.typed})

    assert "data-unsaved-input" in entry.answer.content.decode()


@pytest.mark.django_db
@pytest.mark.parametrize("route", ["core:zeitstrom", "core:handover", "core:tally_increment", "core:home"])
def test_every_page_with_such_an_input_asks_before_it_is_lost(client, facility, staff_user, route):
    entry = _Entry(client, facility, staff_user, {})
    PersonalDashboardLayout.objects.create(owner=staff_user, facility=facility, widgets=["tally"])

    html = entry.client.get(reverse(route), {"document_type": str(entry.document_type.pk)}).content.decode()

    script = re.search(r'<script src="[^"]*js/unsaved-input[^"]*"\s+data-question="([^"]*)"', html)
    assert script and script[1] == "Ihre Eingabe ist noch nicht gespeichert und geht verloren. Trotzdem fortfahren?"


@pytest.mark.django_db
@PAGES
def test_a_double_click_on_the_returned_form_counts_once(client, facility, staff_user, extra):
    entry = _Entry(client, facility, staff_user, extra)
    _text, fields = entry.open()
    _the_shift_ends(entry)
    _text, answered = entry.send({**fields, **entry.typed})

    entry.send(answered)
    entry.send(answered)

    assert len(entry.stored()) == 1


@pytest.mark.django_db
@pytest.mark.parametrize(
    "extra",
    [
        {"HTTP_ACCEPT": "application/json"},
        {"HTTP_ACCEPT": "application/json", "HTTP_HX_REQUEST": "true", "HTTP_HX_TARGET": "#tally-panel"},
    ],
    ids=["replay-of-the-queue", "form-built-offline"],
)
def test_the_offline_replay_is_refused_as_before(client, facility, staff_user, extra):
    """A form in the answer would count as stored there, and the numbers would be gone."""
    entry = _Entry(client, facility, staff_user, HTMX)
    _text, fields = entry.open()
    _the_shift_ends(entry)
    entry.extra = extra

    entry.send({**fields, **entry.typed})

    assert entry.answer.status_code == 400
    assert entry.answer.content.decode() == "Anonyme Kontakte im aktuellen Zeitfenster"
    assert entry.stored() == []


@pytest.mark.django_db
def test_a_tile_of_another_shift_is_refused_as_before(client, facility, staff_user):
    """The tile with one button per value has no form that could come back."""
    entry = _Entry(client, facility, staff_user, HTMX)
    _text, fields = entry.open()
    _the_shift_ends(entry)
    entry.extra = {**HTMX, "HTTP_HX_TARGET": f"tally-row-{entry.document_type.pk}"}

    entry.send({**fields, **entry.typed})

    assert entry.answer.status_code == 400
    assert entry.stored() == []
