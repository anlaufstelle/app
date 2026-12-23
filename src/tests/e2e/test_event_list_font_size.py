"""The event list at default font sizes from 12 to 32 px, on narrow phones and on paper (Refs #3368).

People and deletion requests are measured for their sort control beside a selection.

The default font size is switched in the open page (CDP), as the browser setting does: rem lengths and
the rem conditions of media queries follow it. One login therefore covers every size.
"""

import json
import re
import uuid
from itertools import combinations
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import expect

from ._helpers import django_shell
from .test_event_list import filter_by

pytestmark = pytest.mark.e2e

RANGE = "date_from=2017-05-01&date_to=2017-05-31"
SIZES = (12, 16, 28, 32)
HINT = "Sortieren hebt die Auswahl auf."
HOLD_TEXT = "Aufbewahrungssperre (Legal Hold) · Schreibgeschützt"
COLUMNS = ["own:base:occurred_at", "own:base:document_type", "client:base:pseudonym", "own:base:id"]


@pytest.fixture(scope="module")
def contacts(e2e_env):
    """Three contacts of one day; the last one is under a legal hold."""
    marker = "Schrift-" + uuid.uuid4().hex[:8]
    lines = django_shell(
        e2e_env,
        f"""
import json
from datetime import datetime
from django.utils import timezone
from core.models import Case, Client, DocumentType, Event, Facility, LegalHold, User

facility = Facility.objects.get(name='Hauptstelle')
actor = User.objects.get(username='miriam')
person = Client.objects.create(facility=facility, pseudonym='{marker}', contact_stage='identified', created_by=actor)
case = Case.objects.create(facility=facility, client=person, title='{marker}', created_by=actor)
kind = DocumentType.objects.create(facility=facility, name='{marker}', entity_type='event', sensitivity='normal')
events = [
    Event.objects.create(
        facility=facility, document_type=kind, client=person, case=case, created_by=actor, data_json={{}},
        occurred_at=timezone.make_aware(datetime(2017, 5, 10, hour)),
    )
    for hour in (9, 10, 11)
]
LegalHold.objects.create(
    facility=facility, target_type='Event', target_id=events[2].pk, reason='{marker}',
    created_by=User.objects.get(username='emma'),
)
print('DATA ' + json.dumps([str(event.pk) for event in events]))
""",
    )
    try:
        yield json.loads(next(line[5:] for line in lines if line.startswith("DATA ")))
    finally:
        django_shell(
            e2e_env,
            f"""
from django.db import connection
from core.models import Case, Client, DocumentType, Event, EventHistory, LegalHold
LegalHold.objects.filter(reason='{marker}').delete()
with connection.cursor() as cursor:
    cursor.execute('ALTER TABLE core_eventhistory DISABLE TRIGGER eventhistory_no_delete')
    try:
        EventHistory.objects.filter(event__document_type__name='{marker}').delete()
        Event.objects.filter(document_type__name='{marker}').delete()
    finally:
        cursor.execute('ALTER TABLE core_eventhistory ENABLE ALWAYS TRIGGER eventhistory_no_delete')
Case.objects.filter(title='{marker}').delete()
DocumentType.objects.filter(name='{marker}').delete()
Client.objects.filter(pseudonym='{marker}').delete()
""",
        )


@pytest.fixture
def custom_columns(e2e_env):
    """Personal columns of the lead for the duration of one test."""
    scope = (
        "from core.models import Facility, PersonalListColumns, User\n"
        "scope = {'facility': Facility.objects.get(name='Hauptstelle'),"
        " 'owner': User.objects.get(username='emma'), 'list_kind': 'events'}\n"
    )
    before = django_shell(
        e2e_env,
        scope + "fields = ('columns', 'linked_columns', 'layout', 'revision')\n"
        "import json\n"
        "print('DATA ' + json.dumps(PersonalListColumns.objects.filter(**scope).values(*fields).first()))\n"
        f"PersonalListColumns.objects.update_or_create(**scope, defaults={{'columns': {COLUMNS!r}}})\n",
    )
    previous = json.loads(next(line[5:] for line in before if line.startswith("DATA ")))
    try:
        yield
    finally:
        restore = (
            "PersonalListColumns.objects.filter(**scope).delete()\n"
            if previous is None
            else f"PersonalListColumns.objects.update_or_create(**scope, defaults={previous!r})\n"
        )
        django_shell(e2e_env, scope + restore)


class Screen:
    """Font size and width of one open page."""

    def __init__(self, page):
        self.page = page
        self.cdp = page.context.new_cdp_session(page)
        self.size = 16

    def font(self, size):
        self.size = size
        self.cdp.send("Page.setFontSizes", {"fontSizes": {"standard": size}})
        # A width no measurement uses, so that the next one always evaluates the media queries again.
        self.width(1000 + size)

    def width(self, width):
        self.page.set_viewport_size({"width": width, "height": 1000})
        self.page.wait_for_function(
            """([size, width]) => innerWidth === width &&
                parseFloat(getComputedStyle(document.documentElement).fontSize) === size &&
                matchMedia('(width < 70rem)').matches === (width < 70 * size) &&
                matchMedia('(width < 40rem)').matches === (width < 40 * size)""",
            arg=[self.size, width],
        )


MEASURE = r"""() => {
    const shown = el => !!el && el.checkVisibility();
    const box = el => {
        const r = el.getBoundingClientRect();
        return {name: el.dataset.feedColumn || el.dataset.testid || el.textContent.trim().slice(0, 20),
            left: r.left, right: r.right, top: r.top, bottom: r.bottom, width: r.width, height: r.height};
    };
    const boxes = (root, selector) => Array.from(root.querySelectorAll(selector)).filter(shown).map(box);
    const rows = Array.from(document.querySelectorAll('[data-testid=event-list-row]')).map(row => ({
        row: box(row),
        select: boxes(row, '.event-list-select label')[0] || null,
        id: boxes(row, '.event-list-id a')[0],
        card: boxes(row, '.event-list-card')[0],
        targets: boxes(row, '.event-list-select label, .event-list-id a, .feed-row-header'),
        cells: boxes(row, '.feed-row-time, .feed-row-type, .feed-row-person, .feed-row-details'),
    }));
    return {
        select: shown(document.querySelector('[data-list-sort-select]')),
        headings: boxes(document, '[data-list-sort-link]'),
        allHeadings: document.querySelectorAll('[data-list-sort-link]').length,
        bar: shown(document.querySelector('[data-list-selbar]')),
        rows: rows,
        cells: Array.from(document.querySelectorAll('.event-feed-table td')).filter(shown).map(cell => ({
            ...box(cell), scroll: cell.scrollHeight, client: cell.clientHeight})),
    };
}"""


def overlapping(boxes):
    """Pairs that share more than a rounding error of area."""
    return [
        (a["name"], b["name"])
        for a, b in combinations(boxes, 2)
        if min(a["right"], b["right"]) - max(a["left"], b["left"]) > 0.5
        and min(a["bottom"], b["bottom"]) - max(a["top"], b["top"]) > 0.5
    ]


def assert_one_sort_control(found, headings, where):
    assert found["allHeadings"] > 1, where
    assert found["select"] is not headings, (where, found["headings"])
    assert len(found["headings"]) == (found["allHeadings"] if headings else 0), (where, found["headings"])
    assert not overlapping(found["headings"]), (where, found["headings"])


def open_list(page, base_url):
    page.goto(f"{base_url}/events/?{RANGE}", wait_until="domcontentloaded")
    expect(page.locator("#event-table [data-record-id]")).to_have_count(3)


def choose(page, identifier):
    page.locator(f"[data-list-bulk-item][value='{identifier}']").check()
    expect(page.locator("[x-text=selectionCount]")).to_have_text("1")


def test_sort_control_targets_and_cells_at_every_font_size(lead_page, base_url, contacts):
    page = lead_page
    open_list(page, base_url)
    screen = Screen(page)
    for selected in (False, True):
        screen.font(16)
        screen.width(1280)
        if selected:
            choose(page, contacts[0])
        for size in SIZES:
            screen.font(size)
            one_line = max(1120, 70 * size)
            for width in (390, 700, 768, one_line - 1, one_line):
                screen.width(width)
                found, where = page.evaluate(MEASURE), (selected, size, width)
                assert found["bar"] is selected, where
                assert_one_sort_control(found, width >= one_line, where)
                assert len(found["rows"]) == 3, where
                for row in found["rows"]:
                    assert not overlapping(row["targets"]), (where, row["targets"])
                    assert {cell["name"] for cell in row["cells"]} == {"time", "type", "person", "details"}, where
                    for cell in (*row["targets"], *row["cells"]):
                        assert cell["height"] > 0, (where, cell)
                        assert cell["top"] >= row["row"]["top"] - 1, (where, cell, row["row"])
                        assert cell["bottom"] <= row["row"]["bottom"] + 1, (where, cell, row["row"])
                    if width >= one_line:
                        details = next(cell for cell in row["cells"] if cell["name"] == "details")
                        assert details["width"] >= 160, (where, details)


def test_custom_columns_offer_one_sort_control_and_grow_with_their_content(
    lead_page, base_url, contacts, custom_columns
):
    page = lead_page
    open_list(page, base_url)
    screen = Screen(page)
    for selected in (False, True):
        screen.font(16)
        screen.width(1280)
        if selected:
            choose(page, contacts[0])
        for size in SIZES:
            screen.font(size)
            table = 40 * size
            for width in sorted({390, 700, 768, table - 1, table, 48 * size}):
                screen.width(width)
                found, where = page.evaluate(MEASURE), (selected, size, width)
                assert_one_sort_control(found, width >= table, where)
                assert found["cells"], where
                for cell in found["cells"]:
                    assert cell["scroll"] <= cell["client"] + 1, (where, cell)
                    if width >= table:
                        assert cell["height"] >= 47, (where, cell)  # 48px, less a collapsed border


@pytest.mark.parametrize(("role", "bulk"), [("assistant_page", False), ("lead_page", True)])
def test_card_position_on_narrow_phones_with_and_without_bulk_selection(request, base_url, contacts, role, bulk):
    """Below 20rem selection and ID share a line above the card, otherwise they stand beside it."""
    page = request.getfixturevalue(role)
    open_list(page, base_url)
    screen = Screen(page)
    for selected in (False, True) if bulk else (False,):
        if selected:
            choose(page, contacts[0])
        for size in SIZES:
            screen.font(size)
            for width in (320, 390):
                screen.width(width)
                found, where = page.evaluate(MEASURE), (role, selected, size, width)
                assert len(found["rows"]) == 3, where
                for parts in found["rows"]:
                    row, select, identifier, card = (parts[key] for key in ("row", "select", "id", "card"))
                    assert (select is not None) is bulk, where
                    assert not overlapping(parts["targets"]), (where, parts["targets"])
                    if width < 20 * size:
                        assert abs(card["left"] - row["left"]) <= 1, (where, card, row)
                        assert abs(card["right"] - row["right"]) <= 1, (where, card, row)
                        assert card["top"] >= identifier["bottom"] - 1, (where, card, identifier)
                        if bulk:
                            assert select["right"] <= identifier["left"] + 1, (where, select, identifier)
                            assert identifier["top"] < select["bottom"], (where, select, identifier)
                    else:
                        assert abs(card["top"] - row["top"]) <= 1, (where, card, row)
                        assert card["left"] >= identifier["right"] - 1, (where, card, identifier)
                        if bulk:
                            assert identifier["top"] >= select["bottom"] - 1, (where, select, identifier)


@pytest.mark.parametrize("control", ["field", "heading"])
def test_sorting_clears_the_selection_for_the_next_bulk_action(lead_page, base_url, contacts, control):
    page = lead_page
    page.set_viewport_size({"width": 900 if control == "field" else 1280, "height": 1000})
    open_list(page, base_url)
    bar = page.locator("[data-list-selbar]")
    field = page.get_by_test_id("list-ordering")
    heading = page.locator("[data-list-sort-link]").filter(has_text="Zeit")
    sort = field if control == "field" else heading
    other = heading if control == "field" else field
    choose(page, contacts[0])
    expect(bar).to_be_visible()
    expect(bar).to_contain_text(HINT)
    expect(sort).to_be_visible()
    expect(other).to_be_hidden()
    expect(sort).to_have_accessible_description(HINT)
    if control == "field":
        expect(sort).to_have_accessible_name("Sortierung")
        expect(page.locator("[data-filter-panel-toggle]")).to_be_hidden()
        sort.focus()
        filter_by(
            page,
            lambda: sort.select_option("own:base:occurred_at"),
            expected={"sort": ["own:base:occurred_at"]},
        )
        expect(field).to_have_value("own:base:occurred_at")
        expect(field).to_be_focused()
    else:
        heading.click()
        page.wait_for_url(lambda url: parse_qs(urlsplit(url).query).get("sort") == ["own:base:occurred_at"])
    expect(bar).to_be_hidden()
    expect(page.locator("[data-list-bulk-item]:checked")).to_have_count(0)
    expect(sort).to_have_accessible_description("")
    choose(page, contacts[1])
    with page.expect_request(lambda request: request.method == "POST" and "/bulk/events/" in request.url) as info:
        page.get_by_role("button", name="Auswahl prüfen", exact=True).click()
    assert parse_qs(info.value.post_data)["selected"] == [contacts[1]]


LIST_MEASURE = r"""() => {
    const shown = selector => Array.from(document.querySelectorAll(selector)).filter(el => el.checkVisibility());
    const bar = document.querySelector('[data-list-selbar]');
    const frame = document.querySelector('[data-list-frame]');
    return {
        select: shown('[data-list-sort-select]').length,
        label: shown('label[for=list-sort]').length,
        links: shown('[data-list-sort-link]').length,
        names: shown('[data-list-sort-name]').length,
        bar: bar.checkVisibility(),
        sheet: bar.checkVisibility() && getComputedStyle(bar).position === 'fixed',
        room: parseFloat(getComputedStyle(frame).marginBottom),
    };
}"""


@pytest.fixture
def deletion_request(e2e_env, contacts):
    """A pending request of another person, which the lead may select."""
    lines = django_shell(
        e2e_env,
        f"""
from core.models import DeletionRequest, Facility, User
item = DeletionRequest.objects.create(
    facility=Facility.objects.get(name='Hauptstelle'), target_type='Event', target_id='{contacts[1]}',
    reason='Schrifttest', requested_by=User.objects.get(username='miriam'),
)
print('DATA ' + str(item.pk))
""",
    )
    identifier = next(line[5:].strip() for line in lines if line.startswith("DATA "))
    try:
        yield identifier
    finally:
        django_shell(
            e2e_env,
            f"from core.models import DeletionRequest\nDeletionRequest.objects.filter(pk='{identifier}').delete()",
        )


@pytest.fixture
def open_other_list(lead_page, base_url, request):
    """Open the list of people or of deletion requests; return the row to select."""

    def load(kind):
        if kind == "people":
            request.getfixturevalue("contacts")
            lead_page.goto(f"{base_url}/clients/?q=Schrift-", wait_until="domcontentloaded")
            box = lead_page.locator("#client-table [data-list-bulk-item]").first
        else:
            identifier = request.getfixturevalue("deletion_request")
            lead_page.goto(f"{base_url}/deletion-requests/", wait_until="domcontentloaded")
            box = lead_page.locator(f"[data-list-bulk-item][value='{identifier}']")
        expect(box).to_be_visible()
        return box

    return load


@pytest.mark.parametrize("kind", ["people", "deletion_requests"])
def test_other_lists_offer_one_sort_control_with_and_without_selection(lead_page, open_other_list, kind):
    page = lead_page
    box = open_other_list(kind)
    screen = Screen(page)
    for selected in (False, True):
        screen.font(16)
        screen.width(1280)
        if selected:
            box.check()
            expect(page.locator("[x-text=selectionCount]")).to_have_text("1")
        for size in (16, 32):
            screen.font(size)
            for width in sorted({390, 700, 767, 768, 1024, 40 * size, 48 * size - 1, 48 * size}):
                screen.width(width)
                found, where = page.evaluate(LIST_MEASURE), (kind, selected, size, width)
                headings = kind == "people" and width >= 48 * size
                assert found["select"] == found["label"] == (not headings), (where, found)
                assert (found["links"] > 0) is headings, (where, found)
                # Between sm and md the head of the table is there, but only names its columns.
                assert (found["names"] > 0) is (kind == "people" and 40 * size <= width < 48 * size), (where, found)
                assert found["bar"] is selected, (where, found)
                assert found["sheet"] is (selected and width < 48 * size), (where, found)
                assert found["room"] == (12 * size if found["sheet"] else 0), (where, found)


def test_a_heading_is_plain_text_where_the_select_sorts(lead_page, open_other_list):
    """Below md the name stays for screen readers, but nothing there can be reached or activated."""
    page = lead_page
    open_other_list("people")
    heading = page.get_by_role("columnheader", name=re.compile("Pseudonym"))
    link = heading.get_by_role("link", name="Pseudonym")
    for width in (700, 1280):
        page.set_viewport_size({"width": width, "height": 1000})
        expect(heading).to_have_count(1)
        expect(link).to_have_count(1 if width == 1280 else 0)
        expect(heading).to_have_text(re.compile(r"^\s*Pseudonym\s*·\s*ID\s*$"))


@pytest.mark.parametrize("kind", ["people", "deletion_requests"])
def test_sorting_another_list_clears_its_selection(lead_page, open_other_list, kind):
    page = lead_page
    page.set_viewport_size({"width": 1280, "height": 1000})
    box = open_other_list(kind)
    heading = page.locator("[data-list-sort-link]").first
    sort = heading if kind == "people" else page.get_by_test_id("list-ordering")
    box.check()
    bar = page.locator("[data-list-selbar]")
    expect(bar).to_contain_text(HINT)
    expect(sort).to_be_visible()
    expect(sort).to_have_accessible_description(HINT)
    if kind == "people":
        sort.click()
    else:
        sort.select_option(index=1)
    page.wait_for_url(lambda url: bool(parse_qs(urlsplit(url).query).get("sort")))
    expect(bar).to_be_hidden()
    expect(page.locator("[data-list-bulk-item]:checked")).to_have_count(0)


def test_print_shows_the_entries_without_controls(lead_page, base_url, contacts):
    page = lead_page
    open_list(page, base_url)
    choose(page, contacts[0])
    page.emulate_media(media="print")
    screen = Screen(page)
    controls = page.locator(
        "[data-list-toolbar], [data-list-selbar], [data-list-sort-select], "
        "[data-list-bulk-item], [data-list-bulk-master], .event-list-hold, "
        "#event-table button:not([data-testid=event-card-toggle]), #event-table .feed-row-by > [aria-hidden=true]"
    )
    hold = page.locator(".event-list-card > span").filter(has_text=HOLD_TEXT)
    for size in SIZES:
        screen.font(size)
        for width in (794, 1123):  # A4 portrait and landscape at 96 dpi
            screen.width(width)
            where = (size, width)
            assert controls.evaluate_all("els => els.filter(el => el.checkVisibility()).length") == 0, where
            expect(hold).to_have_count(1)
            assert hold.is_visible(), where
            rows = page.evaluate(MEASURE)["rows"]
            assert len(rows) == 3, where
            for row in rows:
                assert row["id"]["bottom"] <= row["row"]["bottom"] + 1, (where, row)
                assert {"time", "type", "person"} <= {cell["name"] for cell in row["cells"]}, (where, row)
                for cell in row["cells"]:
                    assert cell["height"] > 0 and cell["bottom"] <= row["row"]["bottom"] + 1, (where, cell)
            assert not overlapping([row["row"] for row in rows]), (where, rows)
            for column, texts in {"time": ["11:00", "10:00", "09:00"], "person": ["Schrift-"] * 3}.items():
                shown = page.locator(f"[data-testid=event-list-row] [data-feed-column={column}]").all_inner_texts()
                assert [text.strip()[: len(want)] for text, want in zip(shown, texts, strict=True)] == texts, where
