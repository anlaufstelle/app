import pytest
from playwright.sync_api import expect

pytestmark = pytest.mark.e2e


def test_dashboard_links_keep_their_own_audit_filters(super_admin_page, base_url):
    page = super_admin_page
    for path, name, group in (
        ("/system/", "Kritische Ereignisse", "system"),
        ("/system/compliance/", "Kritische Audit-Events (24h)", "compliance"),
    ):
        page.goto(base_url + path, wait_until="domcontentloaded")
        page.get_by_role("link", name=name, exact=True).click()
        expect(page.locator("#filter-critical")).to_have_value(group)
        expect(page.get_by_role("checkbox", name="Letzte 24 Stunden")).to_be_checked()
        assert f"critical={group}&hours=24" in page.get_by_test_id("system-audit-export-json").get_attribute("href")
        page.get_by_role("link", name="Zurücksetzen").click()
        expect(page.locator("#filter-critical")).to_have_value("")
