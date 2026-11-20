"""Abnahme des Wissensbereichs im Browser (Refs #94)."""

from uuid import uuid4

import pytest
from playwright.sync_api import expect

pytestmark = pytest.mark.e2e


def test_legacy_editorial_bookmark_redirects_with_its_filters(base_url, lead_page):
    lead_page.goto(f"{base_url}/wissen/redaktion/?status=draft")

    expect(lead_page).to_have_url(f"{base_url}/knowledge/redaktion/?status=draft")
    expect(lead_page.get_by_label("Status", exact=True)).to_have_value("draft")


def test_draft_publication_search_and_archive(base_url, lead_page, assistant_page):
    title = f"Ablauf {uuid4().hex[:8]}"
    lead_page.get_by_test_id("nav-knowledge").click()
    lead_page.get_by_role("link", name="Artikel anlegen").click()
    lead_page.locator('[name="artikel-titel"]').fill(title)
    lead_page.locator('[name="artikel-kategorie"]').select_option("ablaeufe")
    body = lead_page.locator('[name="artikel-inhalt"]')
    body.fill("## Erster Schritt\n\n**Anrufen**\n\n## Zweiter Schritt\n\nRückmeldung")
    lead_page.get_by_role("button", name="Entwurf speichern").click()
    article_url = lead_page.url.removesuffix("bearbeiten/")

    assert assistant_page.goto(article_url).status == 404
    lead_page.get_by_role("button", name="Veröffentlichen").click()
    expect(lead_page).to_have_url(article_url)
    assistant_page.goto(article_url)
    expect(assistant_page.get_by_role("heading", name=title)).to_be_visible()
    toc = assistant_page.get_by_role("navigation", name="Inhaltsverzeichnis")
    toc.get_by_role("link", name="Zweiter Schritt").press("Enter")
    expect(assistant_page).to_have_url(article_url + "#abschnitt-zweiter-schritt")
    expect(assistant_page.get_by_test_id("knowledge-markdown").locator("strong")).to_have_text("Anrufen")

    lead_page.get_by_role("link", name="Bearbeiten", exact=True).click()
    body.fill("## Geändert\n\nInternes Stichwort")
    lead_page.get_by_role("button", name="Entwurf speichern").click()
    assistant_page.goto(f"{base_url}/knowledge/")
    search = assistant_page.get_by_test_id("global-search-input")
    search.fill("Internes Stichwort")
    search.press("Enter")
    expect(assistant_page.get_by_text("Keine passenden Artikel gefunden.")).to_be_visible()

    lead_page.get_by_role("button", name="Veröffentlichen").click()
    assistant_page.reload()
    expect(assistant_page.get_by_role("link", name=title)).to_be_visible()

    lead_page.goto(article_url + "archivieren/")
    lead_page.get_by_role("button", name="Artikel archivieren").click()
    expect(lead_page).to_have_url(f"{base_url}/knowledge/redaktion/")
    editorial = lead_page.get_by_role("table", name="Redaktion")
    expect(editorial.get_by_role("columnheader")).to_have_text(
        ["", "ID", "Titel", "Kategorie", "Status", "Zuletzt geändert am"]
    )
    expect(editorial.locator("[data-list-bulk-master]")).to_be_visible()
    row = editorial.get_by_role("row").filter(has_text=title)
    expect(row).to_contain_text("Archiviert")
    assert assistant_page.goto(article_url).status == 404
    row.get_by_role("link", name=title).click()
    expect(lead_page).to_have_url(article_url)
    expect(lead_page.get_by_role("heading", name=title)).to_be_visible()
    expect(lead_page.get_by_role("link", name="Bearbeiten")).to_have_count(0)
    lead_page.get_by_role("link", name="Versionshistorie").click()
    expect(lead_page.get_by_role("heading", name="Versionshistorie")).to_be_visible()
    lead_page.goto(article_url)
    lead_page.get_by_role("link", name="Reaktivieren").click()
    lead_page.get_by_role("button", name="Reaktivieren").click()
    expect(row.get_by_role("link", name=title)).to_be_visible()
    assistant_page.goto(article_url)
    expect(assistant_page.get_by_role("heading", name=title)).to_be_visible()
