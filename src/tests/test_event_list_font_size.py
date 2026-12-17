"""Event list layout at different browser default font sizes and in print (Refs #3318)."""

import re

import pytest

from core.models import LegalHold
from tests import test_event_list_feed_layout as layout
from tests.test_a11y_board_navigation import TreeParser, find


@pytest.fixture(params=[12, 14, 16, 20, 24, 32])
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


def test_one_line_tracks_leave_room_for_the_details(rem):
    """The tracks are fixed in px, the sidebar (15rem), page padding (2 x 2rem) and row controls follow the font."""
    tracks = layout.rule(".event-list-row .feed-row-header", (layout.WIDE,))["grid-template-columns"]
    tracks = re.sub(r"minmax\(0,(\d+px)\)", r"\1", tracks).split()
    fixed = sum(layout.px(track) for track in tracks if track.endswith("px"))
    controls = max(44, 2.75 * rem) + 4.5 * rem
    details = one_line_from(rem) - 19 * rem - 2 - controls - fixed - 12 * (len(tracks) - 1) - 0.875 * rem
    assert details >= 160, details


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
