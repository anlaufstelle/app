import re
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import expect

from tests.e2e._helpers import wait_for_active_service_worker

pytestmark = pytest.mark.e2e


def test_activity_navigation_desktop_and_mobile(base_url, lead_page, mobile_authenticated_page):
    lead_page.goto(f"{base_url}/zeitstrom/")
    desktop_entry = lead_page.get_by_test_id("nav-activities")
    desktop_entry.click()
    expect(lead_page).to_have_url(f"{base_url}/activities/")
    expect(desktop_entry).to_have_attribute("aria-current", "page")

    mobile = mobile_authenticated_page
    mobile.goto(f"{base_url}/zeitstrom/")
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
        detail_row = page.locator("[data-activity-detail-row]").first
        expect(detail_row.get_by_text("Objekttyp:")).to_be_visible()
        details.locator("summary").press("Enter")
        expect(detail_row.get_by_text("Objekttyp:")).to_be_hidden()
    finally:
        context.close()


def _open_activity_list_from_zeitstrom(page, base_url, shift):
    page.goto(f"{base_url}/zeitstrom/?type=activities&time_filter={shift}")
    page.get_by_role("link", name="Zur Aktivitätenliste").click()
    url = urlsplit(page.url)
    assert url.path == "/activities/"
    filters = parse_qs(url.query)
    assert filters["date_from"] == filters["date_to"]
    return filters


def test_activity_details_can_be_opened_individually_and_together(base_url, lead_page):
    lead_page.goto(f"{base_url}/activities/")
    rows = lead_page.locator("[data-activity-row]")
    details = lead_page.locator("[data-activity-detail-row]")
    opened = lead_page.locator("[data-activity-detail-row]:visible")
    total = rows.count()
    assert total > 1
    expect(opened).to_have_count(0)

    rows.first.locator('td[data-label="Aktion"]').click()
    expect(opened).to_have_count(1)
    expect(details.first.locator("td")).to_have_attribute("colspan", "6")
    rows.first.locator('td[data-label="Aktion"]').click()
    expect(opened).to_have_count(0)
    rows.first.locator("summary").press("Enter")
    expect(opened).to_have_count(1)
    expect(details.first.get_by_text("Objekttyp:")).to_be_visible()
    lead_page.get_by_role("button", name="Alle aufklappen").click()
    expect(opened).to_have_count(total)

    rows.first.locator("summary").click()
    expect(opened).to_have_count(total - 1)
    lead_page.get_by_role("button", name="Alle aufklappen").click()
    expect(opened).to_have_count(total)
    lead_page.get_by_role("button", name="Alle einklappen").click()
    expect(opened).to_have_count(0)


@pytest.mark.parametrize("width", [1280, 375])
def test_event_back_link_returns_to_filtered_activities(base_url, lead_page, width):
    page = lead_page
    page.set_viewport_size({"width": width, "height": 800})
    page.goto(f"{base_url}/activities/")
    wait_for_active_service_worker(page)
    page.get_by_role("combobox", name="Objekttyp").select_option("event")
    expect(page).to_have_url(re.compile(r"object_type=event"))
    source = page.url

    row = page.locator('[data-activity-row]:has(+ [data-activity-detail-row] a[href^="/events/"])').first
    summary = row.locator("summary")
    summary.press("Enter")
    detail = page.locator(f"#{summary.get_attribute('aria-controls')}")
    detail.get_by_role("link", name="Zum Objekt").click()

    back_link = page.get_by_test_id("back-link")
    expect(back_link).to_have_text("Aktivitäten")
    expect(back_link).to_have_attribute("href", source.removeprefix(base_url))
    if width == 375:
        expect(page.locator("#mobile-page-orientation").get_by_test_id("back-link")).to_be_visible()

    page.reload()
    expect(back_link).to_have_text("Aktivitäten")
    back_link.press("Enter")
    expect(page).to_have_url(source)
    expect(page.get_by_role("combobox", name="Objekttyp")).to_have_value("event")
    assert page.evaluate('() => performance.getEntriesByType("navigation")[0].type') == "back_forward"


def test_zeitstrom_activity_list_filters_and_restores_url(base_url, lead_page):
    # A chosen shift travels to the list; the whole day is the list's default
    # and carries no time_filter (Refs #2996).
    lead_page.goto(f"{base_url}/zeitstrom/?type=activities&time_filter=all")
    shift = lead_page.get_by_test_id("zeitstrom-shift-select").locator("option:not([value='all'])").first
    shift_pk = shift.get_attribute("value")
    assert _open_activity_list_from_zeitstrom(lead_page, base_url, shift_pk)["time_filter"] == [shift_pk]
    assert "time_filter" not in _open_activity_list_from_zeitstrom(lead_page, base_url, "all")

    lead_page.get_by_role("link", name="Alle zurücksetzen").click()
    expect(lead_page).to_have_url(f"{base_url}/activities/?no_default=1")
    expect(lead_page.get_by_role("link", name="Filter entfernen: Zeitraum", exact=False)).to_have_count(0)
    table = lead_page.get_by_role("table", name="Aktivitäten")
    expect(table.get_by_role("columnheader")).to_have_count(6)
    expect(table.get_by_role("columnheader", name="Aktionen")).to_be_visible()
    object_type = lead_page.get_by_role("combobox", name="Objekttyp")
    object_type.select_option("client")
    expect(lead_page).to_have_url(re.compile(r"object_type=client"))
    expect(table.locator("details summary").first).to_be_visible()

    search = lead_page.get_by_test_id("global-search-input")
    missing = "zzz-aktivitaeten-pruefung-nichts"
    search.fill(missing)
    with lead_page.expect_response(lambda response: missing in response.url) as search_response:
        search.press("Enter")
    result = search_response.value
    assert parse_qs(urlsplit(result.url).query, keep_blank_values=True)["q"] == [missing]
    expect(lead_page).to_have_url(re.compile(r"(?=.*object_type=client)(?=.*q=zzz)"))
    expect(lead_page.locator("#activity-results").get_by_text("Keine passenden Aktivitäten gefunden.")).to_be_visible()
    lead_page.get_by_role("button", name="Suche zurücksetzen").click()
    expect(table.locator("details summary").first).to_be_visible()
    expect(object_type).to_have_value("client")
    lead_page.go_back()
    expect(object_type).to_have_value("")
