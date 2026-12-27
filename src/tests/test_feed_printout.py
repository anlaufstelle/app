"""Rows of the timeline, search, home page and handover on paper (Refs #3368).

The print styles hide every button, and a row that expands is a button. These tests resolve input.css
against the delivered markup; they do not measure a layout. The event list has its own tests in
test_event_list_font_size.py.
"""

import re
from datetime import datetime
from pathlib import Path

import pytest
from django.contrib.contenttypes.models import ContentType
from django.urls import reverse
from django.utils import timezone

from core.models import Activity, DocumentType, Event, TimeFilter, WorkItem
from core.services.system import get_active_bans
from core.services.system.ban_details import ban_list_fingerprint
from tests import test_bans
from tests import test_event_list_feed_layout as layout
from tests._factories import insert_event_past_save
from tests.test_a11y_board_navigation import find
from tests.test_handover_crisis_preview import ELEVATED_VALUE, NORMAL_VALUE
from tests.test_handover_crisis_preview import setup as handover_events  # noqa: F401  (fixture)

pytestmark = pytest.mark.django_db

active_ban_event = test_bans.active_ban_event
doc_type_hausverbot = test_bans.doc_type_hausverbot

DAY = "2026-03-10"
PAPER = (718, 794, 1047, 1123)  # A4 portrait and landscape at 96 dpi, with and without 1 cm margins


def at(hour):
    return timezone.make_aware(datetime(2026, 3, 10, hour, 15))


@pytest.fixture
def day(facility, staff_user, client_identified, doc_type_contact):
    """One card of every kind on ``DAY``; the contact is identified, the counted one anonymous."""
    shared = {"facility": facility, "document_type": doc_type_contact, "created_by": staff_user}
    contact = Event.objects.create(
        **shared, client=client_identified, occurred_at=at(9), data_json={"dauer": 15}, search_text="PRINT_NEEDLE"
    )
    Event.objects.filter(pk=contact.pk).update(search_text="PRINT_NEEDLE")
    Event.objects.create(**shared, occurred_at=at(10), is_anonymous=True, created_via=Event.CreatedVia.TALLY)
    Activity.objects.create(
        facility=facility,
        actor=staff_user,
        verb=Activity.Verb.UPDATED,
        target_type=ContentType.objects.get_for_model(client_identified),
        target_id=client_identified.pk,
        occurred_at=at(11),
    )
    ban = DocumentType.objects.create(facility=facility, name="Ban", system_type="ban", min_contact_stage="identified")
    insert_event_past_save(
        facility=facility,
        document_type=ban,
        client=client_identified,
        occurred_at=at(12),
        created_by=staff_user,
    )
    task = WorkItem.objects.create(facility=facility, title="Print task", created_by=staff_user)
    WorkItem.objects.filter(pk=task.pk).update(created_at=at(13))
    return contact


def open_page(client, user, name, params):
    root = layout.page(client, user, name, params)
    return root, layout.Cascade(root)


def feed_rows(root):
    return [node for node in root.iter() if "feed-row-header" in layout.classes(node)]


def texts(cascade, nodes, width, monkeypatch, medium):
    """Rendered text of each node on ``medium``; an empty text where the node is not laid out."""
    monkeypatch.setattr(layout, "MEDIUM", medium)
    return [
        layout.normalized(cascade.rendered_text(node, width)) if cascade.rendered(node, width) else "" for node in nodes
    ]


def assert_only_these_buttons_print(part, cascade, rows, monkeypatch):
    others = [node for node in part.iter("button") if node not in rows]
    monkeypatch.setattr(layout, "MEDIUM", "print")
    for width in PAPER:
        assert not [node.get("class") for node in others if cascade.rendered(node, width)], width


FEEDS = {
    "timeline": ("core:zeitstrom", {"date": DAY, "time_filter": "all"}, ["event", "tally", "activity", "ban", "task"]),
    "timeline refresh": (
        "core:zeitstrom_feed_partial",
        {"date": DAY, "time_filter": "all"},
        ["event", "tally", "activity", "ban", "task"],
    ),
    "search": ("core:search", {"q": "PRINT_NEEDLE", "type": "event"}, ["event"]),
}


@pytest.mark.parametrize("user", ["assistant_user", "lead_user"])
@pytest.mark.parametrize("feed", FEEDS)
def test_feed_rows_print_as_on_screen(client, request, day, monkeypatch, feed, user):
    """Paper takes the row from the same markup: time, type and person, masked as on screen."""
    name, params, kinds = FEEDS[feed]
    root, cascade = open_page(client, request.getfixturevalue(user), name, params)
    rows = feed_rows(root)
    starts = {
        "event": f"09:15 {day.document_type.name} {day.client.pseudonym}",
        "tally": "10–11 1 gezählt anonym",
        "activity": f"11:15 {Activity.Verb.UPDATED.label} {day.client.pseudonym}",
        "ban": f"12:15 Ban {day.client.pseudonym}",
        "task": "13:15 Print task",
    }
    if feed == "search":
        starts["event"] = f"09:15 10.03.26 {day.document_type.name} {day.client.pseudonym}"
    for width in PAPER:
        on_screen = texts(cascade, rows, width, monkeypatch, "screen")
        assert texts(cascade, rows, width, monkeypatch, "print") == on_screen, width
        for kind in kinds:
            assert sum(text.startswith(starts[kind]) for text in on_screen) == 1, (width, kind, on_screen)
        assert len(rows) == len(kinds)


def test_home_page_prints_its_feed(client, staff_user, sample_event, monkeypatch):
    root, cascade = open_page(client, staff_user, "core:home", {})
    feed = find(root, "data-testid", "dashboard-feed")
    rows = feed_rows(feed)
    toggle = find(root, "data-testid", "event-card-toggle")
    assert toggle in rows
    for width in PAPER:
        on_screen = texts(cascade, rows, width, monkeypatch, "screen")
        assert sample_event.client.pseudonym in on_screen[rows.index(toggle)], width
        assert texts(cascade, rows, width, monkeypatch, "print") == on_screen, width
    assert_only_these_buttons_print(feed, cascade, rows, monkeypatch)


@pytest.mark.parametrize("anonymous", [False, True], ids=["identified", "anonymous"])
def test_an_anonymous_contact_stays_anonymous_on_paper(client, lead_user, day, monkeypatch, anonymous):
    if anonymous:
        Event.objects.filter(pk=day.pk).update(is_anonymous=True)
    root, cascade = open_page(client, lead_user, *FEEDS["timeline refresh"][:2])
    person = find(find(root, "data-testid", "event-card-toggle"), "data-feed-column", "person")
    for width in PAPER:
        (printed,) = texts(cascade, [person], width, monkeypatch, "print")
        assert printed == ("Anonym" if anonymous else day.client.pseudonym), width


@pytest.mark.parametrize("feed", ["timeline", "search"])
def test_feeds_print_no_controls(client, lead_user, day, monkeypatch, feed):
    name, params, _ = FEEDS[feed]
    root, cascade = open_page(client, lead_user, name, params)
    rows = feed_rows(root)
    arrows = [list(find(row, "data-feed-column", "by"))[-1] for row in rows if row.tag == "button"]
    assert arrows and all(arrow.get("aria-hidden") == "true" for arrow in arrows)
    for width in PAPER:
        monkeypatch.setattr(layout, "MEDIUM", "screen")
        assert all(cascade.rendered(arrow, width) for arrow in arrows), width
        monkeypatch.setattr(layout, "MEDIUM", "print")
        assert not any(cascade.rendered(arrow, width) for arrow in arrows), width
    assert_only_these_buttons_print(find(root, "data-page-content", ""), cascade, rows, monkeypatch)


@pytest.mark.parametrize("user", ["assistant_user", "staff_user"])
def test_handover_highlights_print_as_on_screen(client, request, handover_events, monkeypatch, user):  # noqa: F811
    """Crisis talks and bans with readable fields expand, so their line is a button, too."""
    root, cascade = open_page(client, request.getfixturevalue(user), "core:handover", {"time_filter": "all"})
    toggles = [
        node for node in root.iter("button") if (node.get("aria-controls") or "").startswith("highlight-detail-")
    ]
    # The assistant may read no field of the second crisis talk; its line is plain text for this role.
    assert len(toggles) == (2 if user == "assistant_user" else 3)
    arrows = [node for toggle in toggles for node in toggle if node.get("aria-hidden") == "true"]
    assert len(arrows) == len(toggles)
    *_, summary = [node for node in root.iter("div") if set(toggles) <= set(node.iter("button"))]
    for width in PAPER:
        on_screen = texts(cascade, [*toggles, summary], width, monkeypatch, "screen")
        assert sorted(text.split(" ", 1)[1].split(" ")[0] for text in on_screen[:-1]) == (
            ["Hausverbot", *["Krisengespräch"] * (len(toggles) - 1)]
        ), width
        assert texts(cascade, [*toggles, summary], width, monkeypatch, "print") == on_screen, width
        assert NORMAL_VALUE in on_screen[-1], width
        assert (ELEVATED_VALUE in on_screen[-1]) is (user == "staff_user"), width
        assert not any(cascade.rendered(arrow, width) for arrow in arrows), width
    assert_only_these_buttons_print(find(root, "data-page-content", ""), cascade, toggles, monkeypatch)


# --- active bans -------------------------------------------------------------


BAN_PAGES = {"home": "core:home", "timeline": "core:zeitstrom"}


@pytest.mark.parametrize("user", ["assistant_user", "staff_user"])
@pytest.mark.parametrize("details", ["shown", "hidden"])
@pytest.mark.parametrize("name", BAN_PAGES)
def test_number_of_active_bans_prints_and_hidden_details_stay_hidden(
    client, request, active_ban_event, monkeypatch, name, details, user
):
    user = request.getfixturevalue(user)
    client.force_login(user)
    if details == "hidden":
        choice = f"hide:{ban_list_fingerprint(user, user.facility, get_active_bans(user.facility, user=user))}"
        address = "core:home" if name == "home" else "core:zeitstrom_ban_details"
        assert client.post(reverse(address), {"ban_details": choice}).status_code == 302
    elif name == "home":  # The role default starts with the details closed (Refs #3684).
        assert client.post(reverse("core:home"), {"ban_details": "show"}).status_code == 302
    root, cascade = open_page(client, user, BAN_PAGES[name], {})
    content = find(root, "data-page-content", "")
    if name == "home":
        menu = find(content, "data-testid", "dashboard-new")  # styled by quick-create.css, which Cascade does not read
        cascade.parents[menu].remove(menu)
    toggles = [
        node for node in content.iter("button") if node.get("name") == "ban_details" and node.get("aria-expanded")
    ]
    assert [node.get("aria-expanded") for node in toggles] == [str(details == "shown").lower()]
    ban_rows = [node for node in content.iter("div") if node.get("data-testid") == "zeitstrom-ban-row"]
    pseudonym = active_ban_event.client.pseudonym
    arrows = [node for node in toggles[0].iter("span") if node.get("aria-hidden") == "true"]
    assert len(arrows) == (1 if name == "home" else 0)
    for width in PAPER:
        shown = {}
        for medium in ("screen", "print"):
            assert texts(cascade, toggles, width, monkeypatch, medium) == ["1 Hausverbot aktiv"], (width, medium)
            rows = texts(cascade, ban_rows, width, monkeypatch, medium)
            assert [pseudonym in row for row in rows if row] == ([True] if details == "shown" else []), (width, medium)
            shown[medium] = sum(text.count(pseudonym) for text in texts(cascade, [content], width, monkeypatch, medium))
        assert shown["print"] == shown["screen"], (width, shown)
        assert not any(cascade.rendered(arrow, width) for arrow in arrows), width  # MEDIUM is still "print"
    assert_only_these_buttons_print(content, cascade, [*toggles, *feed_rows(root)], monkeypatch)


# --- day and shift -----------------------------------------------------------


@pytest.fixture
def early_shift(facility):
    return TimeFilter.objects.create(facility=facility, label="Early", start_time="08:00", end_time="16:00")


def as_alpine_leaves_it(root):
    """Scripting on: no cloak and no fallback."""
    for node in root.iter():
        node.attrib.pop("x-cloak", None)
        for child in [child for child in node if child.tag == "noscript"]:
            node.remove(child)


@pytest.mark.parametrize("script", [True, False], ids=["script", "no-script"])
@pytest.mark.parametrize("shift", ["Early", "Ganzer Tag"])
@pytest.mark.parametrize("name", ["core:zeitstrom", "core:handover"])
def test_day_and_shift_print_once(client, staff_user, early_shift, monkeypatch, name, shift, script):
    params = {"date": DAY, "time_filter": str(early_shift.pk) if shift == "Early" else "all"}
    root = layout.page(client, staff_user, name, params)
    if script:
        as_alpine_leaves_it(root)
    content = find(root, "data-page-content", "")
    for note in [node for node in content.iter() if node.get("id") == "handover-note"]:
        note.clear()  # Every note names the shift it belongs to.
    cascade = layout.Cascade(root)
    trigger = find(root, "id", "zeitstrom-selection-trigger")
    for width in (390, 639, *PAPER, 1280):
        (paper,) = texts(cascade, [content], width, monkeypatch, "print")
        assert paper.count("10. März") == 1, (width, paper)
        assert "10.03." not in paper, (width, paper)
        assert paper.count(shift) == 1, (width, paper)
        assert paper.replace(" – ", "–").count("08:00–16:00") == (1 if shift == "Early" else 0), (width, paper)
        if script:
            (screen,) = texts(cascade, [content], width, monkeypatch, "screen")
            assert screen.count("10. März") == 1, (width, screen)
    assert_only_these_buttons_print(content, cascade, [trigger], monkeypatch)


def test_printed_shift_leaves_out_that_it_is_running(client, staff_user, early_shift, midday_clock, monkeypatch):
    root = layout.page(client, staff_user, "core:zeitstrom", {})
    as_alpine_leaves_it(root)
    cascade = layout.Cascade(root)
    trigger = find(root, "id", "zeitstrom-selection-trigger")
    (screen,) = texts(cascade, [trigger], 390, monkeypatch, "screen")
    (paper,) = texts(cascade, [trigger], 390, monkeypatch, "print")
    assert screen.endswith("Early 08:00–16:00 · läuft")
    assert paper == screen.removesuffix(" · läuft")


@pytest.mark.parametrize(
    ("name", "control"),
    [
        ("core:zeitstrom", "zeitstrom-create-event"),
        ("core:zeitstrom", "zeitstrom-create-menu"),
        ("core:offline_zeitstrom_shell", "zeitstrom-create-event"),
    ],
)
def test_create_controls_do_not_print(client, staff_user, monkeypatch, name, control):
    """Online and offline, "Kontakt dokumentieren" and the "Neu" menu stay on screen and off paper (Refs #3368)."""
    root, cascade = open_page(client, staff_user, name, {})
    button = find(root, "data-testid", control)
    monkeypatch.setattr(layout, "MEDIUM", "screen")
    assert cascade.rendered(button, 1280)
    monkeypatch.setattr(layout, "MEDIUM", "print")
    assert not [width for width in (390, *PAPER, 1280) if cascade.rendered(button, width)]


# --- filters and links to create records -------------------------------------


def choose(select, value):
    """The choice a browser holds after the select changed; it shows the text of that option only."""
    for option in select.iter("option"):
        option.attrib.pop("selected", None)
        if option.get("value") == value:
            option.set("selected", "")
        else:
            option.text = ""


FILTERS = {
    "none": ("", False, ""),
    "type": ("activities", False, "Aktive Filter: Aktivitäten"),
    "document type": ("", True, "Aktive Filter: Dokumentationstyp: Kontakt"),
    "both": ("events", True, "Aktive Filter: Kontakte Dokumentationstyp: Kontakt"),
}


@pytest.mark.parametrize("loaded_with", [False, True], ids=["loaded-unfiltered", "loaded-filtered"])
@pytest.mark.parametrize("filters", FILTERS)
def test_timeline_prints_what_filters_it_and_no_filter_controls(
    client, staff_user, doc_type_contact, monkeypatch, filters, loaded_with
):
    """The document type changes without a page load, so the page as delivered must not decide what prints."""
    feed_type, by_document_type, expected = FILTERS[filters]
    delivered = str(doc_type_contact.pk) if loaded_with else ""
    root = layout.page(client, staff_user, "core:zeitstrom", {"type": feed_type, "doc_type": delivered})
    content = find(root, "data-page-content", "")
    chips = [node for node in content.iter("a") if node.get("data-testid") == "zeitstrom-filter-chip"]
    assert len(chips) == 5
    select = find(content, "id", "filter-doc-type")
    choose(select, str(doc_type_contact.pk) if by_document_type else "")
    cascade = layout.Cascade(root)
    controls = cascade.parents[chips[0]]
    for width in (390, 643, *PAPER):
        assert texts(cascade, chips, width, monkeypatch, "screen") == [
            "Alle",
            "Kontakte",
            "Aktivitäten",
            "Aufgaben",
            "Hausverbote",
        ], width
        (screen,) = texts(cascade, [controls], width, monkeypatch, "screen")
        assert "Aktive Filter" not in screen and "Dokumentationstyp:" not in screen, (width, screen)
        assert cascade.rendered(select, width), width
        assert texts(cascade, chips, width, monkeypatch, "print") == [""] * 5, width
        assert texts(cascade, [controls], width, monkeypatch, "print") == [expected], width
        assert cascade.rendered(select, width) is by_document_type, width  # Its value prints as text.


@pytest.mark.parametrize("name", ["core:zeitstrom", "core:handover"])
def test_links_to_create_records_do_not_print(client, staff_user, monkeypatch, name):
    root, cascade = open_page(client, staff_user, name, {})
    menu = find(root, "data-testid", "zeitstrom-create-menu")
    link = find(root, "data-testid", "zeitstrom-create-event")
    for width in (390, 643, *PAPER, 1280):
        for part in (menu, link):
            monkeypatch.setattr(layout, "MEDIUM", "screen")
            assert cascade.rendered(part, width) is (width >= 768), width
            monkeypatch.setattr(layout, "MEDIUM", "print")
            assert not cascade.rendered(part, width), width


def test_value_of_the_document_type_prints_without_the_look_of_a_field():
    """A select keeps its frame and arrow in print unless the style sheet takes them away."""
    declarations = layout.rule(".timeline-doc-type > select", ("print",))
    assert declarations["appearance"] == "none"
    assert declarations["border"].startswith("0")
    assert declarations["background"].startswith("none")


# --- wide tables -------------------------------------------------------------


TABLE_FRAME = re.compile(r'<div\b[^>]*\bclass="([^"]*\boverflow-(?:x-)?(?:auto|scroll)\b[^"]*)"[^>]*>\s*<table\b')


def test_every_scrolling_table_wraps_on_paper():
    """Paper cannot scroll sideways: a table that keeps its width on screen loses its right columns.

    Whether the columns fit is measured in a browser; this holds the rule and that it reaches every frame.
    """
    frame = '[class*="overflow-x-auto"]'
    assert layout.rule(frame, ("print",)) == {"overflow": "visible !important"}
    for cell in ("th", "td"):
        declarations = layout.rule(f"{frame} {cell}", ("print",))
        assert declarations["white-space"] == "normal !important", cell
        assert layout.rule(f"{frame} {cell} *", ("print",))["white-space"] == "normal !important", cell
        assert int(re.match(r"\d+", declarations["padding-inline"])[0]) <= 4, cell
    # Long values may break anywhere, headings only between words where that is enough.
    assert layout.rule(f"{frame} td", ("print",))["overflow-wrap"] == "anywhere"
    assert layout.rule(f"{frame} th", ("print",))["overflow-wrap"] == "break-word"

    templates = Path(layout.__file__).resolve().parents[1] / "templates"
    frames = [
        (path.relative_to(templates), classes)
        for path in sorted(templates.rglob("*.html"))
        for classes in TABLE_FRAME.findall(path.read_text())
    ]
    assert len(frames) >= 25
    assert not [found for found in frames if "overflow-x-auto" not in found[1]]
