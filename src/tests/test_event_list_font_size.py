"""Event list layout at different browser default font sizes and in print (Refs #3318)."""

import re
from pathlib import Path

import pytest

from core.models import LegalHold, PersonalListColumns
from tests import test_event_list_feed_layout as layout
from tests.test_a11y_board_navigation import TreeParser, find


@pytest.fixture(params=[12, 14, 16, 20, 24, 28, 32])
def rem(request, monkeypatch):
    size = request.param
    breakpoints = {key: width // layout.REM * size for key, width in layout.BREAKPOINTS.items()}
    monkeypatch.setattr(layout, "REM", size)
    monkeypatch.setattr(layout, "BREAKPOINTS", breakpoints)
    return size


def one_line_from(rem):
    return max(1120, 70 * rem)


def test_event_list_has_exactly_one_sort_control(rem):
    root = TreeParser(
        '<div data-list-frame><select data-list-sort-select class="md:hidden"></select>'
        '<noscript><button class="md:hidden"></button></noscript><div class="event-list-heading"></div></div>'
    ).root
    cascade = layout.Cascade(root)
    select, button, heading = (
        next(root.iter("select")),
        next(root.iter("button")),
        find(root, "class", "event-list-heading"),
    )
    one_line = one_line_from(rem)
    for width in (700, 768, 1024, 1280, 48 * rem - 0.01, 48 * rem, 70 * rem, one_line - 0.01, one_line):
        assert cascade.rendered(select, width) == cascade.rendered(button, width) == (width < one_line), width
        assert cascade.rendered(heading, width) == (width >= one_line), width


def sort_controls(root, width):
    """The kinds of sort control laid out at ``width``: the select with its button, the headings."""
    cascade = layout.Cascade(root)
    select = find(root, "data-list-sort-select", "")
    (button,) = [node for node in root.iter("button") if layout.normalized(node.text or "") == "Sortieren"]
    headings = [node for node in root.iter("a") if node.get("data-testid") == "list-sort-header"]
    assert headings
    shown = {cascade.rendered(node, width) for node in headings}
    assert len(shown) == 1, width
    # Without JavaScript the button sends the select, so both come and go together.
    assert cascade.rendered(select, width) == cascade.rendered(button, width), width
    return (["select"] if cascade.rendered(select, width) else []) + (["headings"] if shown == {True} else [])


@pytest.mark.django_db
def test_one_sort_control_at_every_width_with_and_without_selection(client, lead_user, sample_event, rem):
    root = layout.page(client, lead_user)
    one_line = one_line_from(rem)
    widths = (320, 576, 640, 700, 767, 768, 1024, 1119, 1120, 1280, 48 * rem - 0.01, 48 * rem)
    for selected in (False, True):
        if selected:
            find(root, "data-list-bulk-item", "").set("checked", "")
        for width in (*widths, 70 * rem - 0.01, 70 * rem, one_line - 0.01, one_line, one_line + 400):
            expected = ["select"] if width < one_line else ["headings"]
            assert sort_controls(root, width) == expected, (selected, width)


@pytest.mark.django_db
def test_custom_columns_offer_one_sort_control_with_and_without_selection(client, lead_user, sample_event, rem):
    """The table head is laid out from 40rem, whatever the px width or md."""
    PersonalListColumns.objects.create(
        facility=lead_user.facility,
        owner=lead_user,
        list_kind="events",
        columns=["own:base:occurred_at", "own:base:document_type", "own:base:id"],
    )
    root = layout.page(client, lead_user)
    for selected in (False, True):
        if selected:
            find(root, "data-list-bulk-item", "").set("checked", "")
        for width in (320, 639, 640, 700, 767, 768, 1280, 40 * rem - 0.01, 40 * rem, 48 * rem - 0.01, 48 * rem):
            expected = ["select"] if width < 40 * rem else ["headings"]
            assert sort_controls(root, width) == expected, (selected, width)


@pytest.mark.django_db
def test_selection_leaves_only_the_sort_field_of_the_toolbar_above_the_bar(client, lead_user, sample_event, rem):
    root = layout.page(client, lead_user)
    toolbar = find(root, "data-list-toolbar", "")
    find(root, "data-list-bulk-item", "").set("checked", "")
    cascade = layout.Cascade(root)
    filters = find(toolbar, "data-filter-panel-toggle", "")
    label = next(node for node in toolbar.iter("label") if node.get("for") == "list-sort")
    bar = find(root, "data-list-selbar", "")
    for width in (320, 576, 767, 768, 1024, 48 * rem - 0.01, 48 * rem, one_line_from(rem) - 0.01):
        assert cascade.rendered(bar, width), width
        assert cascade.rendered(label, width), width
        # On phones the bar is a sheet and the toolbar stays; from md the bar takes its place.
        assert cascade.rendered(filters, width) == (width < max(768, 48 * rem)), width


@pytest.mark.django_db
@pytest.mark.parametrize("columns", [None, ["own:base:occurred_at", "own:base:id"]], ids=["default", "custom"])
def test_selection_bar_says_that_sorting_clears_the_selection(client, lead_user, sample_event, columns):
    if columns:
        PersonalListColumns.objects.create(
            facility=lead_user.facility, owner=lead_user, list_kind="events", columns=columns
        )
    root = layout.page(client, lead_user)
    bar = find(root, "data-list-selbar", "")
    hint = find(bar, "data-list-sort-hint", "")
    assert layout.normalized(hint.text) == "Sortieren hebt die Auswahl auf."
    assert [node.get("id") for node in root.iter() if node.get("id") == hint.get("id")] == ["bulk-events-sort-hint"]


@pytest.mark.django_db
def test_other_lists_carry_no_sort_hint(client, lead_user, client_identified, case_open, deletion_request):
    for name in ("client_list", "case_list", "deletion_request_list", "knowledge_editorial"):
        root = layout.page(client, lead_user, f"core:{name}")
        assert not [node for node in root.iter() if node.get("data-list-sort-hint") is not None], name


def one_line_tracks():
    tracks = layout.rule(".event-list-row .feed-row-header", (layout.WIDE,))["grid-template-columns"]
    return re.sub(r"minmax\(0,(\d+px)\)", r"\1", tracks).split()


def test_one_line_tracks_leave_room_for_the_details(rem):
    """The tracks are fixed in px; sidebar, page padding, row controls and gaps follow the font.

    The page itself grows no further than the maximum width in base.html.
    """
    base = (Path(__file__).resolve().parents[1] / "templates/base.html").read_text()
    (page_limit,) = re.findall(r'class="max-w-\[(\d+)px\] mx-auto px-4 [^"]*\bmd:px-8\b[^"]*" data-page-content', base)
    tracks = one_line_tracks()
    fixed = sum(layout.px(track) for track in tracks if track.endswith("px"))
    page = min(int(page_limit), one_line_from(rem) - 15 * rem) - 2 * 2 * rem - 2
    controls = max(44, 2.75 * rem) + 4.5 * rem
    details = page - controls - fixed - 0.75 * rem * (len(tracks) - 1) - 0.875 * rem
    assert details >= 160, details


def test_heading_links_do_not_reach_into_the_next_column(rem):
    """A sort link is at least 2.75rem wide, the time track is 52px at every font size."""
    _edge, time, *others = [layout.px(track) for track in one_line_tracks() if track.endswith("px")]
    assert all(2.75 * rem <= track for track in (*others, 4.5 * rem)), others
    limits = active_rules(".event-list-heading .feed-row-time > a", one_line_from(rem))
    capped = limits.get("min-width") == "min(2.75rem, 100%)"
    link = min(2.75 * rem, time) if capped else 2.75 * rem
    assert link <= time + 0.75 * rem, link


def active_rules(selector, width):
    return {
        key: value
        for media, name, declarations in layout.css_rules()
        if name == selector and all(layout.media_holds(query, width) for query in media)
        for key, value in declarations.items()
    }


def test_id_and_selection_tracks_scale_with_their_targets(rem):
    assert layout.rule(".event-list-row")["grid-template-columns"] == "4.5rem minmax(0,1fr)"
    for width in (700, 768, 1024, 1280, 40 * rem - 0.01, 40 * rem):
        bulk = active_rules(".event-list-row-bulk", width)
        if width < 40 * rem:
            assert "grid-template-columns" not in bulk, width
        else:
            assert bulk["grid-template-columns"] == "max(44px,2.75rem) 4.5rem minmax(0,1fr)", width


def test_narrow_phone_gives_the_card_the_full_width(rem):
    """Below 20rem selection and ID share the first line; a phone at the usual font size keeps them beside the card."""
    for width in (320, 375, 430, 20 * rem - 0.01, 20 * rem):
        card = active_rules(".event-list-row > .event-list-card", width)
        identifier = active_rules(".event-list-row-bulk > .event-list-id", width)
        if width < 20 * rem:
            assert (card["grid-column"], card["grid-row"]) == ("1 / -1", "2"), width
            assert identifier["grid-column"] == "2", width
            assert active_rules(".event-list-row > .event-list-id", width)["grid-row"] == "1", width
        else:
            assert not card and "grid-column" not in identifier, width


def test_card_keeps_two_lines_even_when_the_shared_feed_has_switched_to_one(rem):
    for width in (48 * rem - 0.01, 48 * rem, 70 * rem - 0.01, one_line_from(rem) - 0.01):
        details = active_rules(".event-list-card .feed-row-details", width)
        assert details["grid-row-start"] == "2", width
        assert details["grid-column"] == ("2 / span 3" if width < 48 * rem else "2 / span 2"), width
        if width < 48 * rem:
            by = active_rules(".event-list-card .feed-row-by", width)
            assert (by["grid-column-start"], by["grid-row"]) == ("5", "1 / span 2"), width


def test_custom_column_height_only_applies_to_table_cells(rem):
    for width in (700, 768, 1024, 1280, 40 * rem - 0.01, 40 * rem):
        cell = active_rules(":where(.event-feed-table > tbody > tr[data-pk] > td)", width)
        assert cell.get("height", "auto") == ("48px" if width >= 40 * rem else "auto"), width


@pytest.mark.django_db
def test_legal_hold_prints_outside_the_hidden_button(client, lead_user, admin_user, sample_event):
    (free,) = layout.rows_of(layout.page(client, lead_user))
    assert not [node for node in free.iter() if "print:block" in layout.classes(node)]
    LegalHold.objects.create(
        facility=sample_event.facility,
        target_type="Event",
        target_id=sample_event.pk,
        created_by=admin_user,
        reason="print test",
    )
    (held,) = layout.rows_of(layout.page(client, lead_user))
    card = find(held, "class", "event-list-card")
    (notice,) = [node for node in card if "print:block" in layout.classes(node)]
    assert "hidden" in layout.classes(notice)
    assert notice.get("aria-hidden") == "true"
    assert layout.visible_text(notice) == layout.HOLD_TEXT
    assert layout.rule("button", ("print",))["display"] == "none !important"
