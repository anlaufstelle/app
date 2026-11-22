"""Editorial status and category filters on the real HTMX form."""

import re
from uuid import uuid4

import pytest
from playwright.sync_api import expect

pytestmark = pytest.mark.e2e


def test_editorial_filters_update_results_and_keep_category_after_removing_status(lead_page, base_url):
    draft_title = f"Ablauf {uuid4().hex[:8]}"
    for title, button in [(draft_title, "Entwurf speichern"), ("Publizierter Ablauf", "Veröffentlichen")]:
        lead_page.goto(f"{base_url}/knowledge/redaktion/")
        lead_page.get_by_role("link", name="Artikel anlegen").click()
        lead_page.locator('[name="artikel-titel"]').fill(title)
        lead_page.locator('[name="artikel-kategorie"]').select_option("ablaeufe")
        lead_page.locator('[name="artikel-inhalt"]').fill("Ein Ablauf für das Team.")
        lead_page.get_by_role("button", name=button).click()
        expect(lead_page.get_by_role("heading", name="Artikel anlegen")).to_have_count(0)

    lead_page.goto(f"{base_url}/knowledge/redaktion/")
    lead_page.get_by_label("Kategorie", exact=True).select_option("ablaeufe")
    expect(lead_page).to_have_url(re.compile(r"[?&]category=ablaeufe"))
    lead_page.get_by_label("Status", exact=True).select_option("draft")
    results = lead_page.get_by_role("table", name="Redaktion")
    expect(results.get_by_role("link", name=draft_title, exact=True)).to_be_visible()
    expect(results.get_by_text("Publizierter Ablauf", exact=True)).to_have_count(0)
    expect(lead_page.locator("#knowledge-editorial-status")).to_have_text("1 Artikel gefunden.")
    lead_page.get_by_role("link", name=re.compile(r"Filter entfernen: Status")).click()
    expect(results.get_by_role("link", name="Publizierter Ablauf", exact=True)).to_be_visible()
    expect(lead_page.get_by_label("Kategorie", exact=True)).to_have_value("ablaeufe")
