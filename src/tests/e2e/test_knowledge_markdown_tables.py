"""Wide Markdown tables remain readable on a narrow article view."""

from uuid import uuid4

import pytest
from playwright.sync_api import expect

pytestmark = pytest.mark.e2e


def test_markdown_table_can_scroll_without_widening_the_article(lead_page):
    lead_page.get_by_test_id("nav-knowledge").click()
    lead_page.get_by_role("link", name="Artikel anlegen").click()
    lead_page.locator('[name="artikel-titel"]').fill(f"Tabelle {uuid4().hex[:8]}")
    lead_page.locator('[name="artikel-kategorie"]').select_option("ablaeufe")
    lead_page.locator('[name="artikel-inhalt"]').fill(
        "| Beratungstermin | Ansprechpartnerin | Telefonnummer | Angebotsübersicht | Rückmeldefrist |\n"
        "| --- | :---: | --- | --- | --- |\n"
        "| Dienstag | Testkonto | 0100 | Übersicht | Freitag |"
    )
    lead_page.get_by_role("button", name="Veröffentlichen").click()
    lead_page.set_viewport_size({"width": 390, "height": 844})
    region = lead_page.get_by_role("region", name="Tabelle 1")
    expect(region.get_by_role("table")).to_be_visible()
    centered_header = region.get_by_role("columnheader", name="Ansprechpartnerin")
    expect(centered_header).to_have_css("text-align", "center")
    assert centered_header.get_attribute("style") is None
    assert region.evaluate("(element) => element.scrollWidth > element.clientWidth")
    assert lead_page.evaluate("document.documentElement.scrollWidth === document.documentElement.clientWidth")
    region.focus()
    expect(region).to_be_focused()
