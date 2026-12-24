"""E2E tests for the person and case search of the contacts filter ``/events/``.

The filter no longer renders every person and case as an option. Both fields
search their own endpoint (at most 30 hits); the browser behaviour checked here
is the keyboard path, the retained and the cleared choice, and direct filter
links that show the name of the selected record.
Refs #3343.

All data lives in April 2018 under the ``E2E Filtersuche`` prefix, so the seed
data never leaks into the date-bounded list and cleanup is exact.
"""

import json
import re
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest
from playwright.sync_api import expect

from ._helpers import django_shell

pytestmark = pytest.mark.e2e

PREFIX = "E2E Filtersuche"
RANGE = "date_from=2018-04-01&date_to=2018-04-30"
PEOPLE = 35
LIMIT = 30
TOTAL = 4

_CLEANUP = f"""
from django.db import connection
from core.models import Case, Client, DocumentType, Event, EventHistory

cursor = connection.cursor()
cursor.execute('ALTER TABLE core_eventhistory DISABLE TRIGGER eventhistory_no_delete')
try:
    EventHistory.objects.filter(event__document_type__name__startswith='{PREFIX}').delete()
    Event.objects.filter(document_type__name__startswith='{PREFIX}').delete()
finally:
    cursor.execute('ALTER TABLE core_eventhistory ENABLE ALWAYS TRIGGER eventhistory_no_delete')
Case.objects.filter(title__startswith='{PREFIX}').delete()
DocumentType.objects.filter(name__startswith='{PREFIX}').delete()
Client.objects.filter(pseudonym__startswith='{PREFIX}').delete()
"""

_SETUP = f"""
import json
from datetime import datetime
from django.utils import timezone
from core.models import Case, Client, DocumentType, Event, Facility, User

facility = Facility.objects.get(name='Hauptstelle')
emma = User.objects.get(username='emma')
doc = DocumentType.objects.create(
    facility=facility, name='{PREFIX} Kontakt', entity_type=DocumentType.EntityType.EVENT,
    sensitivity=DocumentType.Sensitivity.NORMAL,
)
people = [
    Client.objects.create(
        facility=facility, contact_stage='identified', pseudonym='{PREFIX}-Person-%02d' % number, created_by=emma
    )
    for number in range(1, {PEOPLE} + 1)
]
case = Case.objects.create(facility=facility, client=people[1], title='{PREFIX} Fall', created_by=emma)


def make(day, client, **extra):
    return Event.objects.create(
        facility=facility, document_type=doc, client=client, data_json={{}}, created_by=emma,
        occurred_at=timezone.make_aware(datetime(2018, 4, day, 10, 0)), **extra,
    )


make(2, people[0])
make(3, people[1], case=case)
make(4, people[1], case=case)
make(5, people[2])

print('DATA ' + json.dumps({{
    'person_1': str(people[0].pk), 'person_2': str(people[1].pk), 'case': str(case.pk),
}}))
"""


@pytest.fixture(scope="module")
def dataset(e2e_env):
    """Create the deterministic people and contacts once per module and remove them afterwards."""
    django_shell(e2e_env, _CLEANUP)
    lines = django_shell(e2e_env, _SETUP)
    payload = next((line[5:] for line in lines if line.startswith("DATA ")), None)
    assert payload, lines
    yield json.loads(payload)
    django_shell(e2e_env, _CLEANUP)


def rows(page):
    return page.locator("#event-table button[aria-controls^='event-detail-']")


def query_of(url):
    return parse_qs(urlsplit(url).query)


def open_list(page, base_url, query):
    page.goto(f"{base_url}/events/?{query}")
    page.wait_for_load_state("domcontentloaded")
    expect(page.locator("#event-filters")).to_be_visible()


def open_filter_panel(page):
    panel = page.locator("#event-filters details[data-filter-panel]")
    if panel.get_attribute("open") is None:
        page.locator("#event-filters [data-filter-panel-toggle]").click()
    expect(panel).to_have_attribute("open", "")


def filter_by(page, action, expected):
    """Wait for the automatic filter response and the URL state it pushes."""

    def matches(url):
        return urlsplit(url).path == "/events/" and all(
            query_of(url).get(name, []) == values for name, values in expected.items()
        )

    with page.expect_response(
        lambda response: matches(response.url) and response.request.resource_type in ("xhr", "fetch")
    ) as info:
        action()
    assert info.value.status == 200
    page.wait_for_url(matches)


def expect_total(page, total):
    expect(page.locator("#event-table")).to_contain_text(re.compile(rf"1–{total} von {total} Einträgen"))


class TestKeyboard:
    def test_choose_keep_and_clear_a_person_with_the_keyboard(self, staff_page, base_url, dataset):
        page = staff_page
        open_list(page, base_url, RANGE)
        expect_total(page, TOTAL)
        open_filter_panel(page)
        field = page.locator("#event-client-search")
        field.focus()
        field.press_sequentially(f"{PREFIX}-Person", delay=20)
        options = page.locator("#event-client-list [role='option']")
        # The search answers at most 30 of the 35 matching people.
        expect(options).to_have_count(LIMIT)
        # The field says so in a status text above the list; the text is no option.
        hint = page.locator("#event-filters [data-filter-autocomplete-more]:visible")
        expect(hint).to_have_text("Weitere Treffer vorhanden, bitte die Suche verfeinern.")
        expect(field).to_have_attribute("aria-expanded", "true")
        page.keyboard.press("ArrowDown")
        page.keyboard.press("ArrowDown")
        expect(field).to_have_attribute("aria-activedescendant", re.compile(r"^event-client-list-option-1$"))
        expect(options.nth(1)).to_have_attribute("aria-selected", "true")

        filter_by(page, lambda: page.keyboard.press("Enter"), {"client": [dataset["person_2"]]})
        expect(rows(page)).to_have_count(2)
        # The choice stays visible in the replaced form and the keyboard focus stays in the field.
        expect(field).to_have_value(f"{PREFIX}-Person-02")
        expect(page.locator("#event-client")).to_have_value(dataset["person_2"])
        expect(field).to_be_focused()
        expect(options).to_have_count(0)
        expect(page.locator("#event-table [data-filter-chip='client']")).to_contain_text(f"{PREFIX}-Person-02")

        # Tab reaches the clear button; Enter removes the choice and filters again.
        page.keyboard.press("Tab")
        clear = page.locator("[data-filter-autocomplete-clear='client']")
        expect(clear).to_be_focused()
        filter_by(page, lambda: page.keyboard.press("Enter"), {"client": []})
        expect_total(page, TOTAL)
        expect(field).to_have_value("")
        expect(page.locator("#event-client")).to_have_value("")
        expect(field).to_be_focused()
        expect(page.locator("#event-table [data-filter-chip='client']")).to_have_count(0)

    def test_choose_a_case_with_the_keyboard(self, staff_page, base_url, dataset):
        page = staff_page
        open_list(page, base_url, RANGE)
        open_filter_panel(page)
        field = page.locator("#event-case-search")
        field.focus()
        field.press_sequentially(f"{PREFIX} Fall", delay=20)
        expect(page.locator("#event-case-list [role='option']")).to_have_count(1)
        expect(page.locator("#event-filters [data-filter-autocomplete-more]:visible")).to_have_count(0)
        page.keyboard.press("ArrowDown")
        filter_by(page, lambda: page.keyboard.press("Enter"), {"case": [dataset["case"]]})
        expect(rows(page)).to_have_count(2)
        expect(field).to_have_value(f"{PREFIX} Fall")

    def test_emptying_the_field_lifts_the_filter_with_one_request(self, staff_page, base_url, dataset):
        page = staff_page
        open_list(page, base_url, f"{RANGE}&client={dataset['person_2']}")
        expect(rows(page)).to_have_count(2)
        open_filter_panel(page)
        field = page.locator("#event-client-search")
        field.focus()
        list_requests = []
        page.on(
            "request",
            lambda request: list_requests.append(request.url) if urlsplit(request.url).path == "/events/" else None,
        )
        page.keyboard.press("ControlOrMeta+a")
        filter_by(page, lambda: page.keyboard.press("Backspace"), {"client": []})
        expect_total(page, TOTAL)
        expect(field).to_have_value("")
        expect(field).to_be_focused()
        expect(page.locator("#event-client")).to_have_value("")
        expect(page.locator("#event-table [data-filter-chip='client']")).to_have_count(0)
        # Leaving the emptied field sends nothing further.
        page.keyboard.press("Tab")
        expect(field).not_to_be_focused()
        assert len(list_requests) == 1, list_requests

    def test_text_without_a_choice_leaves_the_applied_person_in_force(self, staff_page, base_url, dataset):
        page = staff_page
        open_list(page, base_url, f"{RANGE}&client={dataset['person_2']}")
        open_filter_panel(page)
        field = page.locator("#event-client-search")
        field.focus()
        page.keyboard.press("ControlOrMeta+a")
        field.press_sequentially(f"{PREFIX}-Person-01", delay=20)
        expect(page.locator("#event-client-list [role='option']")).to_have_count(1)
        expect(page.locator("#event-client")).to_have_value(dataset["person_2"])
        expect(page.locator("[data-filter-autocomplete-applied]").first).to_be_visible()

        # Leaving without a choice shows the applied person again; the next filter keeps it.
        page.locator("#event-anonymous").focus()
        expect(field).to_have_value(f"{PREFIX}-Person-02")
        expect(page.locator("#event-client-list")).to_be_hidden()
        filter_by(
            page,
            lambda: page.select_option("#event-anonymous", "no"),
            {"client": [dataset["person_2"]], "anonymous": ["no"]},
        )
        expect(rows(page)).to_have_count(2)
        expect(field).to_have_value(f"{PREFIX}-Person-02")

    def test_escape_closes_the_hit_list_before_the_filter_panel(self, staff_page, base_url, dataset):
        page = staff_page
        open_list(page, base_url, RANGE)
        open_filter_panel(page)
        panel = page.locator("#event-filters details[data-filter-panel]")
        field = page.locator("#event-client-search")
        field.focus()
        field.press_sequentially(f"{PREFIX}-Person-01", delay=20)
        expect(page.locator("#event-client-list [role='option']")).to_have_count(1)
        page.keyboard.press("Escape")
        expect(page.locator("#event-client-list")).to_be_hidden()
        expect(panel).to_have_attribute("open", "")
        expect(field).to_be_focused()
        page.keyboard.press("Escape")
        expect(panel).not_to_have_attribute("open", "")


class TestDirectLinks:
    def test_direct_link_shows_the_names_of_person_and_case(self, staff_page, base_url, dataset):
        page = staff_page
        open_list(page, base_url, f"{RANGE}&client={dataset['person_2']}&case={dataset['case']}")
        expect(rows(page)).to_have_count(2)
        open_filter_panel(page)
        expect(page.locator("#event-client-search")).to_have_value(f"{PREFIX}-Person-02")
        expect(page.locator("#event-case-search")).to_have_value(f"{PREFIX} Fall")
        expect(page.locator("#event-client")).to_have_value(dataset["person_2"])
        expect(page.locator("#event-case")).to_have_value(dataset["case"])
        expect(page.locator("[data-filter-autocomplete-clear='client']")).to_be_visible()

    def test_unknown_identifier_in_a_direct_link_shows_no_name_and_no_filter(self, staff_page, base_url, dataset):
        page = staff_page
        open_list(page, base_url, f"{RANGE}&client={uuid4()}&case={uuid4()}")
        expect_total(page, TOTAL)
        open_filter_panel(page)
        expect(page.locator("#event-client-search")).to_have_value("")
        expect(page.locator("#event-case-search")).to_have_value("")
        expect(page.locator("[data-filter-autocomplete-clear='client']")).to_be_hidden()
        expect(page.locator("#event-table [data-filter-chip='client']")).to_have_count(0)

    def test_assistant_gets_no_case_search_and_a_case_link_is_ignored(self, assistant_page, base_url, dataset):
        page = assistant_page
        open_list(page, base_url, f"{RANGE}&case={dataset['case']}")
        expect_total(page, TOTAL)
        open_filter_panel(page)
        expect(page.locator("#event-client-search")).to_be_visible()
        expect(page.locator("#event-case-search")).to_have_count(0)
        expect(page.locator("#event-filters")).not_to_contain_text(f"{PREFIX} Fall")
