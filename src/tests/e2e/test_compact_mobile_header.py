import pytest
from playwright.sync_api import expect

pytestmark = pytest.mark.e2e


def test_compact_header_preserves_orientation_quick_exit_and_search(staff_page, base_url):
    page = staff_page
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(base_url + "/cases/", wait_until="domcontentloaded")
    exit_button = page.get_by_test_id("quick-exit-button")
    slot = page.locator("#mobile-page-orientation")
    heading = slot.get_by_role("heading", level=1, name="Fälle")
    expect(heading).to_be_visible()
    expect(page.get_by_role("heading", level=1)).to_have_count(1)
    search = page.get_by_test_id("global-search-input")
    expect(search).to_be_visible()
    button_box = exit_button.bounding_box()
    assert button_box["x"] + button_box["width"] < search.bounding_box()["x"]
    assert button_box["y"] + button_box["height"] <= heading.bounding_box()["y"]
    exit_button.focus()
    page.keyboard.press("Tab")
    expect(search).to_be_focused()

    page.goto(base_url + "/cases/new/", wait_until="domcontentloaded")
    back = slot.get_by_test_id("back-link")
    expect(back).to_be_visible()
    assert back.bounding_box()["height"] >= 44
    expect(page.get_by_role("heading", level=1, name="Fall anlegen")).to_be_visible()

    page.set_viewport_size({"width": 1280, "height": 850})
    expect(slot).to_be_hidden()
    expect(page.locator("main").get_by_test_id("back-link")).to_be_visible()


def test_search_controls_fit_with_quick_exit_at_320_px(staff_page, base_url):
    page = staff_page
    page.context.add_cookies([{"name": "django_language", "value": "en", "url": base_url}])
    page.set_viewport_size({"width": 320, "height": 800})
    page.goto(base_url + "/knowledge/", wait_until="domcontentloaded")
    search = page.get_by_test_id("global-search-input")
    search.fill("Demo")
    anywhere = page.get_by_role("button", name="Search everywhere")
    clear = page.get_by_role("button", name="Clear search")
    expect(anywhere).to_be_visible()
    expect(clear).to_be_visible()

    exit_box = page.get_by_test_id("quick-exit-button").bounding_box()
    search_box = search.bounding_box()
    clear_box = clear.bounding_box()
    toggle_box = anywhere.bounding_box()

    assert exit_box["x"] + exit_box["width"] < search_box["x"]
    assert search_box["x"] < clear_box["x"]
    assert clear_box["x"] + clear_box["width"] <= toggle_box["x"]
    assert toggle_box["x"] + toggle_box["width"] <= search_box["x"] + search_box["width"]
    assert toggle_box["width"] >= 44 and toggle_box["height"] >= 44
