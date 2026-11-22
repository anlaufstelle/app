from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import expect

from .test_event_list import open_filter_panel

pytestmark = pytest.mark.e2e


def test_dashboard_links_keep_their_own_audit_filters(super_admin_page, base_url):
    page = super_admin_page
    for path, name, group in (
        ("/system/", "Kritische Ereignisse", "system"),
        ("/system/compliance/", "Kritische Audit-Events (24h)", "compliance"),
    ):
        page.goto(base_url + path, wait_until="domcontentloaded")
        page.get_by_role("link", name=name, exact=True).click()
        open_filter_panel(page, "standard-table")
        critical = page.locator("#standard-table-filters select[name='critical']")
        hours = page.locator("#standard-table-filters select[name='hours']")
        expect(critical).to_have_value(group)
        expect(hours).to_have_value("24")
        export = page.get_by_test_id("system-audit-export-json").get_attribute("href")
        query = parse_qs(urlsplit(export).query)
        assert query["critical"] == [group]
        assert query["hours"] == ["24"]
        page.get_by_role("link", name="Alle zurücksetzen", exact=True).click()
        expect(critical).to_have_value("")
        expect(hours).to_have_value("")
