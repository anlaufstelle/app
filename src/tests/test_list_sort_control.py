"""One sort control per list at every width, font size and selection (Refs #3368).

The lists sort by a select in the toolbar or by their column headings. These tests resolve
input.css against the delivered markup; they do not measure a layout.
"""

import functools

import pytest
from django.urls import reverse

from core.models import PersonalListColumns
from core.services.knowledge import save_article
from core.services.saved_list_filters import mutate_saved_filter
from tests import test_event_list_feed_layout as layout
from tests.test_a11y_board_navigation import TreeParser, find

pytestmark = pytest.mark.django_db

SIZES = (12, 14, 16, 20, 24, 28, 32)
# Route, user, data and the personal columns: (kind, columns) or None for the default columns.
CLIENTS = ("client_list", "lead_user", "client_identified", None)
CLIENTS_CUSTOM = ("client_list", "lead_user", "client_identified", ("clients", ["own:base:pseudonym"]))
CASES = ("case_list", "lead_user", "case_open", None)
CASES_CUSTOM = ("case_list", "lead_user", "case_open", ("cases", ["own:base:title"]))
KNOWLEDGE = ("knowledge_editorial", "lead_user", "article", None)
KNOWLEDGE_CUSTOM = ("knowledge_editorial", "lead_user", "article", ("knowledge", ["own:base:title"]))
FIELD_TEMPLATES = ("config_fieldtemplate_list", "admin_user", "field_template", None)
FIELD_TEMPLATES_CUSTOM = (
    "config_fieldtemplate_list",
    "admin_user",
    "field_template",
    ("field_templates", ["own:base:name"]),
)
AUDIT = ("audit_log", "admin_user", "sample_event", None)
ACTIVITIES = ("activity_list", "lead_user", "activity", None)
DELETION_REQUESTS = ("deletion_request_list", "lead_user", "deletion_request", None)
WITH_BULK_ACTIONS = [CLIENTS, CLIENTS_CUSTOM, CASES, CASES_CUSTOM, KNOWLEDGE, KNOWLEDGE_CUSTOM]
WITH_HEADINGS = [*WITH_BULK_ACTIONS, FIELD_TEMPLATES, FIELD_TEMPLATES_CUSTOM, AUDIT, ACTIVITIES]


def list_id(case):
    return f"{case[0]}-{'custom' if case[3] else 'default'}"


@pytest.fixture
def article(facility, lead_user):
    content = {"artikel-titel": "Ablauf", "artikel-kategorie": "ablaeufe", "artikel-inhalt": "Inhalt"}
    return save_article(facility, lead_user, content, publish=True)


@pytest.fixture
def activity(sample_event, staff_user):
    from core.services.events.crud import soft_delete_event

    soft_delete_event(sample_event, staff_user)


@pytest.fixture
def open_list(client, request):
    def load(case):
        route, user, data, columns = case
        request.getfixturevalue(data)
        user = request.getfixturevalue(user)
        if columns:
            kind, keys = columns
            PersonalListColumns.objects.create(facility=user.facility, owner=user, list_kind=kind, columns=keys)
        return layout.page(client, user, f"core:{route}")

    return load


@pytest.fixture
def font(monkeypatch):
    base = {key: width / layout.REM for key, width in layout.BREAKPOINTS.items()}

    def switch(size):
        monkeypatch.setattr(layout, "REM", size)
        monkeypatch.setattr(layout, "BREAKPOINTS", {key: rem * size for key, rem in base.items()})

    return switch


def widths(size):
    """Usual widths and both sides of every threshold of the lists at this font size."""
    limits = {640, 768, *(rem * size for rem in (40, 48, 70))}
    return sorted({320, 390, 1024, 1280, 1920, *limits, *(limit - 0.01 for limit in limits)})


def select_a_row(root):
    boxes = [node for node in root.iter("input") if node.get("data-list-bulk-item") is not None]
    # Lists with a card layout for phones hold a second checkbox for the same row.
    for box in boxes:
        box.set("checked", "")
    assert boxes


def headings(root):
    return [node for node in root.iter("a") if node.get("data-list-sort-link") is not None]


def sort_select(root):
    """The select, its label and the button that sends it without JavaScript."""
    select = find(root, "data-list-sort-select", "")
    label = next(node for node in root.iter("label") if node.get("for") == select.get("id"))
    (button,) = [node for node in root.iter("button") if layout.normalized(node.text or "") == "Sortieren"]
    return select, label, button


@functools.cache
def screen_reader_only_rules():
    return [
        ([e.removeprefix("@media ") for e in enclosing if e.startswith("@media ")], selector)
        for enclosing, selector, body, _ in layout.css_blocks()
        if "@apply sr-only" in body
    ]


def table_head_is_visually_hidden(cascade, node, width):
    """The head of a card list stays for screen readers only; its links would still take the focus."""
    while node is not None:
        for queries, selector in screen_reader_only_rules():
            if all(layout.media_holds(query, width) for query in queries) and cascade.matches(selector, node):
                return True
        node = cascade.parents.get(node)
    return False


def sort_controls(cascade, root, width):
    """Kinds of sort control at ``width``; a heading link behind a hidden head is a kind of its own."""
    select, _, button = sort_select(root)
    assert cascade.rendered(select, width) == cascade.rendered(button, width), width
    found = {"select"} if cascade.rendered(select, width) else set()
    states = {
        cascade.rendered(link, width)
        and ("hidden headings" if table_head_is_visually_hidden(cascade, link, width) else "headings")
        for link in headings(root)
    }
    return found | (states - {False})


@pytest.mark.parametrize("selected", [False, True], ids=["none", "selected"])
def test_deletion_requests_sort_by_their_select_at_every_width(open_list, font, selected):
    """They have no headings, so the select may never leave with the toolbar."""
    root = open_list(DELETION_REQUESTS)
    assert not headings(root)
    if selected:
        select_a_row(root)
    cascade = layout.Cascade(root)
    for size in SIZES:
        font(size)
        for width in widths(size):
            assert sort_controls(cascade, root, width) == {"select"}, (size, width)
            assert cascade.rendered(find(root, "data-list-selbar", ""), width) is selected, (size, width)


@pytest.mark.parametrize("case", WITH_HEADINGS, ids=list_id)
def test_headings_take_over_from_the_select_at_one_width(open_list, font, case):
    root = open_list(case)
    assert headings(root)
    cascade = layout.Cascade(root)
    for size in SIZES:
        font(size)
        for width in widths(size):
            expected = {"select"} if width < 48 * size else {"headings"}
            assert sort_controls(cascade, root, width) == expected, (size, width)


EVENTS = ("event_list", "lead_user", "sample_event", None)
EVENTS_CUSTOM = ("event_list", "lead_user", "sample_event", ("events", ["own:base:occurred_at"]))


@pytest.mark.parametrize("case", [*WITH_HEADINGS, EVENTS, EVENTS_CUSTOM], ids=list_id)
def test_a_heading_holds_its_name_once(open_list, case):
    """Everything that reads the text of a heading gets hidden elements, too."""
    root = open_list(case)
    parents = layout.Cascade(root).parents
    assert headings(root)
    for link in headings(root):
        texts = [layout.normalized(text) for text in parents[link].itertext()]
        assert texts.count(layout.normalized(link.text)) == 1, texts


def test_editorial_headings_read_as_the_plain_column_names(open_list):
    (table,) = [node for node in open_list(KNOWLEDGE).iter("table") if node.get("aria-label") == "Redaktion"]
    names = [layout.normalized("".join(cell.itertext())) for cell in table.find("thead").iter("th")]
    assert names == ["", "ID", "Titel", "Kategorie", "Status", "Zuletzt geändert am", "Aktionen"]


@pytest.mark.parametrize("case", WITH_HEADINGS, ids=list_id)
def test_headings_keep_their_names_where_they_do_not_sort(open_list, font, case):
    """Every column that shows at a width keeps its name, once, as a link or as plain text."""
    root = open_list(case)
    cascade = layout.Cascade(root)
    links = headings(root)
    # The plain name is generated from its attribute; the text of the heading holds only the link's.
    (drawn,) = [rule for rule in layout.css_rules() if rule[1] == "[data-list-sort-name]::before"]
    assert (drawn[0], drawn[2]) == ((), {"content": "attr(data-list-sort-name)"})
    for size in (12, 16, 32):
        font(size)
        for width in widths(size):
            for link in links:
                heading = cascade.parents[link]
                name = layout.normalized(link.text)
                texts = [
                    layout.normalized(node.get("data-list-sort-name") or node.text or "")
                    for node in heading
                    if node.get("href") in (None, link.get("href")) and cascade.rendered(node, width)
                ]
                assert texts.count(name) == cascade.rendered(heading, width), (size, width, name, texts)


@pytest.mark.parametrize("case", WITH_BULK_ACTIONS, ids=list_id)
def test_a_selection_leaves_one_sort_control(open_list, font, case):
    root = open_list(case)
    select_a_row(root)
    cascade = layout.Cascade(root)
    for size in SIZES:
        font(size)
        for width in widths(size):
            assert cascade.rendered(find(root, "data-list-selbar", ""), width), (size, width)
            expected = {"select"} if width < 48 * size else {"headings"}
            assert sort_controls(cascade, root, width) == expected, (size, width)


@pytest.mark.parametrize("case", [*WITH_BULK_ACTIONS, DELETION_REQUESTS], ids=list_id)
def test_selection_bar_says_that_sorting_clears_the_selection(open_list, case):
    root = open_list(case)
    (hint,) = [node for node in root.iter() if node.get("data-list-sort-hint") is not None]
    assert hint in list(find(root, "data-list-selbar", "").iter())
    assert layout.normalized(hint.text) == "Sortieren hebt die Auswahl auf."
    # The scripts link the sort controls to the hint by this id.
    assert [node.get("id") for node in root.iter()].count(hint.get("id")) == 1


@pytest.mark.parametrize("case", [*WITH_HEADINGS, DELETION_REQUESTS], ids=list_id)
def test_label_shows_and_hides_with_the_select(open_list, font, case):
    root = open_list(case)
    select, label, _ = sort_select(root)
    cascade = layout.Cascade(root)
    for size in (12, 16, 32):
        font(size)
        for width in widths(size):
            assert cascade.rendered(label, width) == cascade.rendered(select, width), (size, width)


@pytest.mark.parametrize("case", [KNOWLEDGE, KNOWLEDGE_CUSTOM], ids=list_id)
def test_one_select_all_checkbox_and_none_behind_the_hidden_head(open_list, font, case):
    root = open_list(case)
    masters = [node for node in root.iter("input") if node.get("data-list-bulk-master") is not None]
    assert len(masters) == 2
    for label in (node for node in root.iter("label") if node.get("x-cloak") is not None):
        del label.attrib["x-cloak"]  # The page as Alpine leaves it; without it neither checkbox works.
    cascade = layout.Cascade(root)
    for size in SIZES:
        font(size)
        for width in widths(size):
            (master,) = [node for node in masters if cascade.rendered(node, width)]
            assert not table_head_is_visually_hidden(cascade, master, width), (size, width)


@pytest.mark.parametrize("case", [*WITH_BULK_ACTIONS, DELETION_REQUESTS, EVENTS, EVENTS_CUSTOM], ids=list_id)
def test_selection_checkboxes_are_not_printed(open_list, monkeypatch, case):
    root = open_list(case)
    for label in (node for node in root.iter("label") if node.get("x-cloak") is not None):
        del label.attrib["x-cloak"]  # The page as Alpine leaves it.
    cascade = layout.Cascade(root)
    kinds = ("data-list-bulk-item", "data-list-bulk-master")
    labels = {
        kind: [node for node in root.iter("label") if any(child.get(kind) is not None for child in node)]
        for kind in kinds
    }
    for width in (794, 1123):  # A4 portrait and landscape at 96 dpi
        shown = {}
        for medium in ("screen", "print"):
            monkeypatch.setattr(layout, "MEDIUM", medium)
            shown[medium] = [sum(cascade.rendered(node, width) for node in labels[kind]) for kind in kinds]
        assert all(shown["screen"]), (width, shown)
        assert shown["print"] == [0, 0], (width, shown)


TASKS = ("workitem_inbox", "staff_user", "sample_workitem", None)
RETENTION = ("retention_dashboard", "lead_user", "retention_proposal", None)


@pytest.mark.parametrize("case", [TASKS, RETENTION], ids=list_id)
def test_selection_of_tasks_and_deletion_proposals_is_not_printed(open_list, monkeypatch, case):
    """These lists have their own checkboxes; the printout keeps the rows and drops the selection."""
    root = open_list(case)
    content = find(root, "data-page-content", "")
    for node in (node for node in content.iter() if node.get("x-cloak") is not None):
        del node.attrib["x-cloak"]  # The page as Alpine leaves it while a row is selected.
    for dialog in list(content.iter("dialog")):
        dialog.clear()  # Closed; Cascade does not know the display of a dialog.
    cascade = layout.Cascade(root)
    boxes = [node for node in content.iter("input") if node.get("type") == "checkbox"]
    assert len(boxes) == 2
    parents = [cascade.parents[box] for box in boxes]
    cards = [node for node in content.iter("div") if {"card", "proposal-card"} & layout.classes(node)]
    assert len(cards) == 1
    for width in (718, 794, 1123):  # A4 portrait with margins, portrait and landscape at 96 dpi
        shown = {}
        for medium in ("screen", "print"):
            monkeypatch.setattr(layout, "MEDIUM", medium)
            shown[medium] = [cascade.rendered(node, width) for node in [*boxes, *parents]]
            assert cascade.rendered(cards[0], width), (medium, width)
        assert all(shown["screen"]), (width, shown)
        assert not any(shown["print"]), (width, shown)
        paper = layout.normalized(cascade.rendered_text(content, width))
        assert "auswählen" not in paper and "ausgewählt" not in paper and "markieren" not in paper, (width, paper)
        assert ("Test-Aufgabe" if case is TASKS else "Frist:") in paper, (width, paper)


@pytest.mark.parametrize("case", [TASKS, CLIENTS, CASES, EVENTS], ids=list_id)
def test_filters_and_views_are_not_printed(client, request, monkeypatch, case):
    """The task list prints like the other lists: rows and headings, neither filters nor saved views."""
    route, user, data, _ = case
    request.getfixturevalue(data)
    user = request.getfixturevalue(user)
    kind = route.removesuffix("_list").removesuffix("_inbox") + "s"
    definition = {"version": 1, "params": {}, "fields": []}
    saved = mutate_saved_filter(user.facility, user, kind, "create", name="Print filter", definition=definition)
    root = layout.page(client, user, f"core:{route}", {"saved": saved.pk})
    content = find(root, "data-page-content", "")
    for dialog in list(content.iter("dialog")):
        dialog.clear()  # Closed; Cascade does not know the display of a dialog.
    cascade = layout.Cascade(root)
    menu = next(node for node in content.iter("summary") if node.get("data-testid") == "list-views-menu")
    name = find(content, "data-testid", "saved-active-name")
    selects = [node for node in content.iter("select") if node.get("id") != "list-sort"]
    assert selects
    for width in (718, 794, 1123):  # A4 portrait with margins, portrait and landscape at 96 dpi
        shown = {}
        for medium in ("screen", "print"):
            monkeypatch.setattr(layout, "MEDIUM", medium)
            shown[medium] = [cascade.rendered(node, width) for node in (menu, name, *selects)]
        assert all(shown["screen"][:2]), (width, shown)
        assert not any(shown["print"]), (width, shown)
        if case is TASKS:
            assert all(shown["screen"][2:7]), (width, shown)
            paper = layout.normalized(cascade.rendered_text(content, width))
            for text in ("Aufgaben", "Offen (1)", "Test-Aufgabe", "In Bearbeitung (0)"):
                assert text in paper, (width, text, paper)


@pytest.mark.parametrize("selected_by", ["checkbox", "attribute"])
def test_room_below_the_list_lasts_as_long_as_the_selection_sheet(font, selected_by):
    """The sheet covers the last rows wherever the bar is fixed to the bottom edge."""
    (bar,) = [body for _, prelude, body, _ in layout.css_blocks() if prelude == ".list-selection-bar"]
    assert "max-md:fixed" in bar.split()
    frame = {
        "checkbox": "[data-list-frame]:has([data-list-bulk-item]:checked)",
        "attribute": "[data-list-frame][data-workitem-selection]",
    }[selected_by]
    for size in SIZES:
        font(size)
        for width in widths(size):
            room = [
                declarations["margin-bottom"]
                for media, selector, declarations in layout.css_rules()
                if selector == frame and "margin-bottom" in declarations
                if all(layout.media_holds(query, width) for query in media)
            ]
            sheet = layout.variant_state("max-md", width)[0]
            assert room == (["12rem"] if sheet else []), (size, width)


@pytest.fixture
def offline_people(client):
    """The offline person list as Alpine leaves it with saved people: loaded, nothing cloaked."""
    root = TreeParser(client.get(reverse("core:offline_client_list_shell")).content.decode()).root
    frame = find(root, "data-list-frame", "")
    parents = layout.Cascade(root).parents
    node = find(root, "id", "list-sort")
    header = next(link for link in root.iter("a") if link.get("data-testid") == "list-sort-header")
    for start in (node, header):
        while start is not None:
            start.attrib.pop("x-cloak", None)
            start = parents.get(start)
    return root, frame


def test_offline_people_have_one_sort_control_at_every_width(offline_people, font):
    root, frame = offline_people
    cascade = layout.Cascade(root)
    select = find(frame, "id", "list-sort")
    (label,) = [node for node in frame.iter("label") if node.get("for") == "list-sort"]
    links = [node for node in frame.iter("a") if node.get("data-testid") == "list-sort-header"]
    assert len(links) == 4
    for size in SIZES:
        font(size)
        for width in widths(size):
            by_select = width < 48 * size
            assert cascade.rendered(select, width) is by_select, (size, width)
            assert cascade.rendered(label, width) is by_select, (size, width)
            # display: none also takes a link from the keyboard and from screen readers.
            assert {cascade.rendered(link, width) for link in links} == {not by_select}, (size, width)


def test_offline_headings_keep_their_names_where_the_select_sorts(offline_people, font):
    root, frame = offline_people
    cascade = layout.Cascade(root)
    headings_ = [node for node in frame.iter() if node.get("role") == "columnheader"]
    names = ["Pseudonym", "Stufe", "Alter", "Letzter sichtbarer Kontakt", "Offline"]
    for size in (12, 16, 32):
        font(size)
        for width in widths(size):
            shown = [node for node in headings_ if cascade.rendered(node, width)]
            assert bool(shown) is (width >= 40 * size), (size, width)
            texts = [
                layout.normalized(
                    " ".join(
                        [
                            cascade.rendered_text(node, width),
                            *(
                                part.get("data-list-sort-name")
                                for part in node
                                if part.get("data-list-sort-name") and cascade.rendered(part, width)
                            ),
                        ]
                    )
                )
                for node in shown
            ]
            # Age and last contact show from md on, together with their cells.
            expected = names if width >= 48 * size else [names[0], names[1], names[4]]
            assert texts == (expected if shown else []), (size, width)


def test_offline_sort_select_never_loads_the_page(offline_people):
    """The shared script of the list frames sends the form of a sort select; offline it must stay."""
    _, frame = offline_people
    select = find(frame, "id", "list-sort")
    (form,) = [node for node in frame.iter("form") if select in list(node.iter("select"))]
    assert form.get("@submit.prevent") is not None
    assert select.get("@change") == "updateFilter"
