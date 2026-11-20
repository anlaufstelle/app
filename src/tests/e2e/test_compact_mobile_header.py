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
    assert heading.bounding_box()["x"] + heading.bounding_box()["width"] < exit_button.bounding_box()["x"]
    assert page.locator("[data-page-content]").bounding_box()["y"] <= 64

    search = page.get_by_role("button", name="Suche öffnen")
    search.focus()
    search.press("Enter")
    expect(page.get_by_test_id("global-search-input")).to_be_focused()
    expect(search).to_have_attribute("aria-expanded", "true")
    search.press("Escape")
    expect(search).to_be_focused()

    page.goto(base_url + "/cases/new/", wait_until="domcontentloaded")
    back = slot.get_by_test_id("back-link")
    expect(back).to_be_visible()
    assert back.bounding_box()["height"] >= 44
    expect(page.get_by_role("heading", level=1, name="Fall anlegen")).to_be_visible()

    page.set_viewport_size({"width": 1280, "height": 850})
    expect(slot).to_be_hidden()
    expect(page.locator("main").get_by_test_id("back-link")).to_be_visible()
