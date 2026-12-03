"""Save a relative editorial period and reload it from a personal shortcut."""

import re
from uuid import uuid4

import pytest
from playwright.sync_api import expect

from .test_event_list import open_filter_panel
from .test_list_field_filters import views_menu

pytestmark = pytest.mark.e2e


def test_pinned_editorial_filter_reloads_the_saved_relative_period(base_url, lead_page):
    name = f"Heutige Änderungen {uuid4().hex[:8]}"
    editorial = f"{base_url}/knowledge/editorial/"
    page = lead_page
    page.goto(editorial)
    open_filter_panel(page, entity="knowledge")
    page.get_by_role("link", name="Heute", exact=True).click()
    relative_period = re.compile(r"[?&]range=today(?:&|$)")
    expect(page).to_have_url(relative_period)

    views_menu(page).get_by_role("link", name="Filter speichern").click()
    page.locator('input[name="name"]').fill(name)
    page.get_by_role("button", name="Filter speichern", exact=True).click()
    expect(page.get_by_test_id("saved-active-name")).to_have_text(name)
    views_menu(page).get_by_role("link", name="Verwalten", exact=True).click()
    page.get_by_role("link", name=f"{name} verwalten", exact=True).click()
    page.get_by_role("button", name="Filter anheften", exact=True).click()
    expect(page.get_by_role("button", name="Anheftung lösen", exact=True)).to_be_visible()

    page.goto(editorial)
    pin = page.get_by_role("group", name="Angeheftete Filter").get_by_role("link", name=name)
    pin.press("Enter")
    expect(pin).to_have_attribute("aria-current", "true")
    expect(page).to_have_url(relative_period)
    expect(page.get_by_test_id("saved-active-name")).to_have_text(name)
