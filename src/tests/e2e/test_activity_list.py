import re
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import expect

pytestmark = pytest.mark.e2e


def test_activity_navigation_desktop_and_mobile(base_url, lead_page, mobile_authenticated_page):
    lead_page.goto(f"{base_url}/")
    desktop_entry = lead_page.get_by_test_id("nav-activities")
    desktop_entry.click()
    expect(lead_page).to_have_url(f"{base_url}/activities/")
    expect(desktop_entry).to_have_attribute("aria-current", "page")

    mobile = mobile_authenticated_page
    mobile.goto(f"{base_url}/")
    more = mobile.get_by_test_id("mobile-nav-more")
    more.click()
    mobile.get_by_test_id("mobile-nav-activities").click()
    expect(mobile).to_have_url(f"{base_url}/activities/")
    expect(more).to_have_attribute("aria-current", "true")


def test_activity_details_open_with_keyboard_without_javascript(browser, base_url, lead_page):
    context = browser.new_context(java_script_enabled=False, storage_state=lead_page.context.storage_state())
    try:
        page = context.new_page()
        page.goto(f"{base_url}/activities/")
        details = page.locator("details[data-activity-details]").first
        expect(details.locator("summary")).to_be_visible()
        details.locator("summary").press("Enter")
        expect(details.get_by_text("Objekttyp:")).to_be_visible()
        details.locator("summary").press("Enter")
        expect(details.get_by_text("Objekttyp:")).to_be_hidden()
    finally:
        context.close()


def _open_activity_list_from_zeitstrom(page, base_url, shift):
    page.goto(f"{base_url}/?type=activities&time_filter={shift}")
    page.get_by_role("link", name="Zur Aktivitätenliste").click()
    url = urlsplit(page.url)
    assert url.path == "/activities/"
    filters = parse_qs(url.query)
    assert filters["date_from"] == filters["date_to"]
    return filters


def test_zeitstrom_activity_list_filters_and_restores_url(base_url, lead_page):
    # A chosen shift travels to the list; the whole day is the list's default
    # and carries no time_filter (Refs #2996).
    lead_page.goto(f"{base_url}/?type=activities&time_filter=all")
    shift = lead_page.get_by_test_id("zeitstrom-shift-select").locator("option:not([value='all'])").first
    shift_pk = shift.get_attribute("value")
    assert _open_activity_list_from_zeitstrom(lead_page, base_url, shift_pk)["time_filter"] == [shift_pk]
    assert "time_filter" not in _open_activity_list_from_zeitstrom(lead_page, base_url, "all")

    lead_page.get_by_role("link", name="Alle zurücksetzen").click()
    table = lead_page.get_by_role("table", name="Aktivitäten")
    expect(table.get_by_role("columnheader")).to_have_count(5)
    object_type = lead_page.get_by_role("combobox", name="Objekttyp")
    object_type.select_option("client")
    expect(lead_page).to_have_url(re.compile(r"object_type=client"))
    expect(table.locator("details summary").first).to_be_visible()

    search = lead_page.get_by_test_id("global-search-input")
    search.fill("zzz-aktivitaeten-pruefung-nichts")
    search.press("Enter")
    expect(table.get_by_text("Keine passenden Aktivitäten gefunden.")).to_be_visible()
    expect(lead_page).to_have_url(re.compile(r"(?=.*object_type=client)(?=.*q=zzz)"))
    lead_page.get_by_role("button", name="Suche zurücksetzen").click()
    expect(table.locator("details summary").first).to_be_visible()
    expect(object_type).to_have_value("client")
    lead_page.go_back()
    expect(object_type).to_have_value("")
