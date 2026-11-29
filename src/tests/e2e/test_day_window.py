"""Browser acceptance for the day and shift selection (Refs #3124).

The start page block opens the event and activity lists in the single-day
mode. Day change, shift choice and "Aus" are plain links and the shift menu
is a native ``<details>``: they work with the keyboard, at phone width and
without JavaScript, and keep the other filters and the sorting.
"""

from __future__ import annotations

from datetime import date, timedelta
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
from playwright.sync_api import expect

pytestmark = pytest.mark.e2e

NIGHT = "Nachtdienst · 22:00–08:00 (+1)"
LISTS = {
    # path, other filter, a sorting the list keeps in its links
    "events": ("/events/", {"mine": "1"}, "-own:base:occurred_at"),
    "activities": ("/activities/", {"verb": "created"}, "own:base:occurred_at"),
}


def _query(page):
    return {key: values[0] for key, values in parse_qs(urlsplit(page.url).query).items()}


def _set_block_visible(page, base_url, visible):
    page.goto(f"{base_url}/start/anpassen/")
    editor = page.get_by_test_id("dashboard-layout-editor")
    checkbox = editor.locator('input[name="visible"][value="day_window"]')
    checkbox.set_checked(visible)
    editor.get_by_role("button", name="Speichern", exact=True).click()
    expect(page).to_have_url(f"{base_url}/start/")


def _open_list_from_block(page, base_url, key, activate):
    page.goto(f"{base_url}/start/")
    block = page.locator('[data-dashboard-widget="day_window"]')
    expect(block).to_be_visible()
    day = date.fromisoformat(block.get_by_test_id("day-window-date").get_attribute("datetime"))
    activate(block.get_by_test_id(f"dashboard-day-window-{key}"))
    expect(page.get_by_test_id("list-day-window")).to_be_visible()
    assert urlsplit(page.url).path == LISTS[key][0]
    assert _query(page) == _day(day)
    return day


def _day(day, **extra):
    return {"day_window": "1", "date_from": day.isoformat(), "date_to": day.isoformat(), **extra}


def _walk_day_window(page, base_url, key, day, activate):
    """Previous day, night shift, off: each step keeps the other filter and the sorting."""
    path, other, sort = LISTS[key]
    kept = {**other, "sort": sort}
    page.goto(f"{base_url}{path}?{urlencode({**kept, **_day(day)})}")
    window = page.get_by_test_id("list-day-window")
    expect(window).to_be_visible()

    activate(window.get_by_test_id("day-window-prev"))
    previous = day - timedelta(days=1)
    expect(window.get_by_test_id("day-window-date")).to_have_attribute("datetime", previous.isoformat())
    assert _query(page) == {**kept, **_day(previous)}

    shifts = window.get_by_test_id("day-window-shifts")
    activate(shifts.locator("summary"))
    expect(shifts).to_have_attribute("open", "")
    activate(shifts.get_by_role("link", name=NIGHT, exact=True))
    expect(shifts.locator("summary")).to_contain_text(NIGHT)
    # The menu is closed again on the new page; the current choice is marked inside it.
    expect(shifts.locator('a[aria-current="true"]')).to_have_text(NIGHT)
    query = _query(page)
    assert query.pop("time_filter")
    assert query == {**kept, **_day(previous)}

    activate(window.get_by_test_id("day-window-off"))
    expect(page.get_by_test_id("day-window-enable")).to_be_visible()
    expect(page.get_by_test_id("list-day-window")).to_have_count(0)
    assert _query(page) == kept


def _press_enter(locator):
    locator.focus()
    expect(locator).to_be_focused()
    locator.press("Enter")


def _tap(locator):
    locator.click()


def test_block_and_lists_work_with_the_keyboard(base_url, staff_page):
    page = staff_page
    _set_block_visible(page, base_url, True)
    try:
        for key in LISTS:
            day = _open_list_from_block(page, base_url, key, _press_enter)
            _walk_day_window(page, base_url, key, day, _press_enter)
    finally:
        _set_block_visible(page, base_url, False)


def test_block_and_lists_fit_a_phone_screen(base_url, staff_page):
    page = staff_page
    page.set_viewport_size({"width": 390, "height": 844})
    _set_block_visible(page, base_url, True)
    try:
        page.goto(f"{base_url}/start/")
        block = page.locator('[data-dashboard-widget="day_window"]')
        expect(block).to_be_visible()
        assert block.bounding_box()["width"] <= 390
        assert page.evaluate("document.documentElement.scrollWidth") <= 390
        for key in LISTS:
            day = _open_list_from_block(page, base_url, key, _tap)
            assert page.evaluate("document.documentElement.scrollWidth") <= 390
            _walk_day_window(page, base_url, key, day, _tap)
    finally:
        _set_block_visible(page, base_url, False)


def test_day_window_links_and_shift_menu_work_without_javascript(browser, base_url, staff_page):
    context = browser.new_context(
        java_script_enabled=False, locale="de-DE", storage_state=staff_page.context.storage_state()
    )
    try:
        page = context.new_page()
        for key, (path, _other, _sort) in LISTS.items():
            page.goto(f"{base_url}{path}")
            page.get_by_test_id("day-window-enable").click()
            day = date.fromisoformat(page.get_by_test_id("day-window-date").get_attribute("datetime"))
            # Without other filters the list adds no_default so no saved default view loads.
            assert {name: value for name, value in _query(page).items() if name != "no_default"} == _day(day)
            _walk_day_window(page, base_url, key, day, _tap)
    finally:
        context.close()
