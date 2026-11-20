import re

import pytest
from playwright.sync_api import expect

from .test_event_list import open_filter_panel

pytestmark = pytest.mark.e2e


@pytest.mark.parametrize("list_path", ("clients", "cases"))
def test_negative_contact_filter_updates_list_and_chip(staff_page, base_url, list_path):
    page = staff_page
    page.goto(f"{base_url}/{list_path}/", wait_until="domcontentloaded")
    open_filter_panel(page, entity={"clients": "client", "cases": "case"}[list_path])
    page.get_by_role("radio", name="Ohne sichtbaren passenden Kontakt").check()
    page.wait_for_url(re.compile(r"[?&]e\.not=1"), timeout=10000)
    expect(page.get_by_role("link", name="Filter entfernen: Ohne sichtbaren passenden Kontakt")).to_be_visible()
