"""The case file on paper (Refs #3368).

Episodes, goals, milestones and collapsible field groups expand by a button that holds their line.
Like test_feed_printout.py, these tests resolve input.css against the delivered markup.
"""

from datetime import date

import pytest
from django.urls import reverse

from core.models import Case, Episode, Milestone, OutcomeGoal
from tests import test_event_list_feed_layout as layout
from tests.test_a11y_board_navigation import TreeParser, find
from tests.test_case_file_frame import grouped_case  # noqa: F401  (fixture)
from tests.test_feed_printout import PAPER, assert_only_these_buttons_print, texts

pytestmark = pytest.mark.django_db


@pytest.fixture
def case_file(grouped_case):  # noqa: F811
    case = grouped_case
    Episode.objects.create(case=case, title="Print running", started_at=date(2026, 3, 1))
    Episode.objects.create(case=case, title="Print ended", started_at=date(2026, 1, 5), ended_at=date(2026, 2, 6))
    goal = OutcomeGoal.objects.create(case=case, title="Print goal", description="Goal text")
    OutcomeGoal.objects.create(case=case, title="Print reached", is_achieved=True, achieved_at=date(2026, 3, 2))
    Milestone.objects.create(goal=goal, title="Print step open", sort_order=1)
    Milestone.objects.create(goal=goal, title="Print step done", sort_order=2, is_completed=True)
    return case


@pytest.fixture(params=["staff_user", "lead_user"])
def reader(request):
    return request.getfixturevalue(request.param)


@pytest.fixture(params=[False, True], ids=["writable", "closed"])
def opened(request, client, case_file, reader):
    if request.param:
        Case.objects.filter(pk=case_file.pk).update(status=Case.Status.CLOSED)
    client.force_login(reader)
    root = TreeParser(client.get(reverse("core:case_detail", args=[case_file.pk])).content.decode()).root
    content = find(root, "data-page-content", "")
    return content, layout.Cascade(root)


def lines(content):
    """Buttons that hold the line of an episode, goal, milestone or field group."""
    found = {}
    for button in content.iter("button"):
        target = button.get("aria-controls") or ""
        if target.endswith("-body") and not target.startswith("case-") or target.startswith("case-field-group-"):
            found[button] = target
    return found


def check_symbols(row):
    return [node for node in row.iter("svg") if "size-[18px]" in layout.classes(node)]


def test_lines_print_as_on_screen(opened, monkeypatch):
    content, cascade = opened
    buttons = list(lines(content))
    for width in PAPER:
        on_screen = texts(cascade, buttons, width, monkeypatch, "screen")
        for start in (
            "Gruppe B",
            "Print running aktiv 1. März 2026 – laufend",
            "Print ended abgeschlossen 5. Januar 2026 – 6. Februar 2026",
            "Print goal offen",
            "Print reached erreicht",
            "Print step open",
            "Print step done",
        ):
            assert sum(text.startswith(start) for text in on_screen) == 1, (width, start, on_screen)
        assert texts(cascade, buttons, width, monkeypatch, "print") == on_screen, width


def test_arrows_and_controls_do_not_print(opened, monkeypatch):
    content, cascade = opened
    buttons = list(lines(content))
    arrows = [node for button in buttons for node in button if node.tag == "svg"]
    assert len(arrows) == len(buttons) == 7
    monkeypatch.setattr(layout, "MEDIUM", "print")
    for width in PAPER:
        assert not any(cascade.rendered(arrow, width) for arrow in arrows), width
    assert_only_these_buttons_print(content, cascade, buttons, monkeypatch)


def test_milestones_print_one_check_symbol_outside_a_button(opened, monkeypatch):
    content, cascade = opened
    rows = [node for node in content.iter("li") if (node.get("id") or "").startswith("milestone-")]
    assert len(rows) == 2
    for row, done in zip(rows, (False, True), strict=True):
        in_buttons = {node for button in row.iter("button") for node in button.iter("svg")}
        for width in PAPER:
            shown = {}
            for medium in ("screen", "print"):
                monkeypatch.setattr(layout, "MEDIUM", medium)
                shown[medium] = [node for node in check_symbols(row) if cascade.rendered(node, width)]
                (symbol,) = shown[medium]
                # A reached milestone has a filled circle with a tick, an open one an empty circle.
                assert ("text-accent" in layout.classes(symbol)) is done, (width, medium)
                assert bool(list(symbol.iter("path"))) is done, (width, medium)
            assert shown["print"][0] not in in_buttons, width


def test_what_is_collapsed_stays_collapsed(opened, monkeypatch):
    content, cascade = opened
    closed = [node for node in content.iter() if node.get("hidden") is not None]
    assert len([node for node in closed if (node.get("id") or "").endswith("-body")]) == 4
    # Collapsed by hand; Alpine leaves this inline style.
    for name in ("case-field-group-", "case-goals-body"):
        (body,) = [node for node in content.iter() if (node.get("id") or "").startswith(name)]
        body.set("style", "display: none;")
        closed.append(body)
    for medium in ("screen", "print"):
        monkeypatch.setattr(layout, "MEDIUM", medium)
        for width in PAPER:
            assert not [node.get("id") for node in closed if cascade.rendered(node, width)], (medium, width)
            text = layout.normalized(cascade.rendered_text(content, width))
            assert "Wert klapp" not in text and "Print goal" not in text
            assert "Gruppe B" in text and "Print running" in text, (medium, width)
