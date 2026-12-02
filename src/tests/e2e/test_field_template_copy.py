import re

import pytest
from playwright.sync_api import expect

pytestmark = pytest.mark.e2e


def test_open_field_template_copy(config_editor_page, base_url):
    page = config_editor_page
    page.goto(base_url + "/config/field-templates/?q=Dauer", wait_until="domcontentloaded")
    # Refs #2946: the ID link opens the template and names it after the short ID.
    row = page.get_by_role("row").filter(has=page.get_by_role("link", name=re.compile(r" · Dauer$")))
    row.get_by_test_id("fieldtemplate-copy-link").click()
    expect(page.get_by_role("heading", level=1)).to_have_text("Neue Feldvorlage")
    expect(page.locator("#id_name")).to_have_value("Dauer (Kopie)")
    expect(page.get_by_text("Erst „Anlegen“ speichert die neue Vorlage.", exact=False)).to_be_visible()
