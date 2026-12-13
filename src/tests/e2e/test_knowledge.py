"""Abnahme des Wissensbereichs im Browser (Refs #94)."""

import re
from datetime import date, timedelta
from uuid import uuid4

import pytest
from playwright.sync_api import expect

from tests.e2e._date_helpers import fill_date
from tests.e2e._helpers import django_shell, enter_sudo_mode

pytestmark = pytest.mark.e2e


def test_article_statistic_filters_and_date_validation(base_url, lead_page):
    lead_page.set_viewport_size({"width": 390, "height": 844})
    lead_page.goto(f"{base_url}/knowledge/editorial/")
    lead_page.get_by_role("link", name="Artikelstatistik", exact=True).press("Enter")
    expect(lead_page).to_have_url(f"{base_url}/knowledge/statistic/")
    expect(lead_page.get_by_role("heading", name="Artikelstatistik")).to_be_visible()
    lead_page.get_by_label("Zeitraum", exact=True).select_option("custom")
    lead_page.get_by_label("Kategorie", exact=True).select_option("checklisten")
    end = lead_page.get_by_role("textbox", name="Bis", exact=True)
    # fill_date waits for date-input-i18n.js: before it, the native date input answers to
    # the same label, and filling "02.01.2000" would leave it empty without an error.
    fill_date(lead_page, "[name='date_from']", "2000-01-02")
    fill_date(lead_page, "[name='date_to']", "2000-01-01")
    apply = lead_page.get_by_role("button", name="Anwenden")
    apply.press("Enter")

    expect(lead_page.get_by_text("Das Enddatum muss am oder nach dem Startdatum liegen.")).to_be_visible()
    expect(end).to_have_value("01.01.2000")
    expect(end).to_be_focused()

    fill_date(lead_page, "[name='date_to']", "2000-01-03")
    apply.press("Enter")
    expect(lead_page).to_have_url(re.compile(r"period=custom.*date_to=2000-01-03.*category=checklisten"))
    expect(lead_page.get_by_test_id("article-statistic-total")).to_have_text("0")
    trend = lead_page.get_by_role("table", name="Artikel im Zeitverlauf")
    expect(trend.get_by_role("rowheader")).to_have_text(["02.01.2000", "03.01.2000"])
    assert lead_page.evaluate("document.documentElement.scrollWidth === document.documentElement.clientWidth")


@pytest.fixture
def measured_articles(e2e_env):
    suffix = uuid4().hex[:8]
    django_shell(
        e2e_env,
        f"""
from core.models import DocumentType, DocumentTypeField, Facility, FieldTemplate, User
from core.services.knowledge import save_article
from core.services.knowledge_schema import assign_knowledge_core_fields

facility = Facility.objects.get(name="Hauptstelle")
lead = User.objects.filter(facility=facility, role=User.Role.LEAD).order_by("username").first()
article_type = DocumentType.objects.create(facility=facility, entity_type="knowledge", name="Aufwandstyp {suffix}")
assign_knowledge_core_fields(article_type)
field = FieldTemplate.objects.create(
    facility=facility, name="Erstellungsdauer {suffix}", field_type="number", is_filterable=True
)
DocumentTypeField.objects.create(document_type=article_type, field_template=field, sort_order=3)
for minutes in ("30", "12"):
    values = {{"artikel-titel": "Aufwand", "artikel-kategorie": "ablaeufe", "artikel-inhalt": "Text"}}
    values[field.slug] = minutes
    save_article(facility, lead, values, document_type=article_type, publish=True)
""",
    )
    yield suffix
    django_shell(
        e2e_env,
        f"""
from core.models import DocumentType, DocumentTypeField, FieldTemplate, KnowledgeArticle

KnowledgeArticle.objects.filter(document_type__name="Aufwandstyp {suffix}").delete()
fields = FieldTemplate.objects.filter(name="Erstellungsdauer {suffix}")
DocumentTypeField.objects.filter(field_template__in=fields).delete()
fields.delete()
DocumentType.objects.filter(name="Aufwandstyp {suffix}").delete()
""",
    )


def test_article_statistic_sums_a_chosen_number_field(lead_page, base_url, measured_articles):
    lead_page.set_viewport_size({"width": 390, "height": 844})
    lead_page.goto(f"{base_url}/knowledge/statistic/")
    lead_page.get_by_label("Dokumentationstyp", exact=True).select_option(label=f"Aufwandstyp {measured_articles}")
    lead_page.get_by_label("Kennzahl", exact=True).select_option(label=f"Erstellungsdauer {measured_articles}")
    lead_page.get_by_role("button", name="Anwenden").press("Enter")

    expect(lead_page).to_have_url(re.compile(r"measure="))
    expect(lead_page.get_by_test_id("article-statistic-measure-sum")).to_have_text("42")
    expect(lead_page.get_by_test_id("article-statistic-measure-average")).to_have_text("21")
    expect(lead_page.get_by_test_id("article-statistic-measure-with-value")).to_have_text("2 von 2")
    expect(lead_page.get_by_role("table", name="Summe im Zeitverlauf")).to_be_visible()
    author_table = lead_page.get_by_role("table", name="Nach Autor/in")
    expect(author_table.get_by_role("columnheader")).to_have_text(["Autor/in", "Anzahl", "Summe", "ØDurchschnitt"])
    expect(author_table.get_by_role("columnheader", name="Durchschnitt", exact=True)).to_be_visible()
    expect(author_table.get_by_role("columnheader", name="Ø")).to_have_count(0)
    expect(author_table.get_by_role("row").nth(1).get_by_role("cell").nth(1)).to_have_text("42")
    assert lead_page.evaluate("document.documentElement.scrollWidth === document.documentElement.clientWidth")


def test_draft_publication_search_and_archive(base_url, lead_page, assistant_page):
    title = f"Ablauf {uuid4().hex[:8]}"
    lead_page.get_by_test_id("nav-knowledge").click()
    lead_page.get_by_role("link", name="Artikel anlegen").click()
    selector = lead_page.get_by_label("Dokumentationstyp", exact=True)
    if selector.count():
        document_type = selector.locator("option").nth(1).get_attribute("value")
        selector.select_option(document_type)
        expect(lead_page.locator('input[name="__article_fields_type"]')).to_have_value(document_type)
    lead_page.locator('[name="artikel-titel"]').fill(title)
    lead_page.locator('[name="artikel-kategorie"]').select_option("ablaeufe")
    body = lead_page.locator('[name="artikel-inhalt"]')
    body.fill("## Erster Schritt\n\n**Anrufen**\n\n## Zweiter Schritt\n\nRückmeldung")
    lead_page.get_by_role("button", name="Entwurf speichern").click()
    expect(lead_page).to_have_url(re.compile(r"/[^/]+/edit/$"))
    article_url = lead_page.url.removesuffix("edit/")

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

    lead_page.goto(article_url + "archive/")
    lead_page.get_by_role("button", name="Artikel archivieren").click()
    expect(lead_page).to_have_url(f"{base_url}/knowledge/editorial/")
    editorial = lead_page.get_by_role("table", name="Redaktion")
    expect(editorial.get_by_role("columnheader")).to_have_text(
        ["", "ID", "Titel", "Kategorie", "Status", "Zuletzt geändert am", "Aktionen"]
    )
    expect(editorial.locator("[data-list-bulk-master]")).to_be_visible()
    row = editorial.get_by_role("row").filter(has_text=title)
    expect(row).to_contain_text("Archiviert")
    assert assistant_page.goto(article_url).status == 404
    row.get_by_test_id("editorial-column-link").click()
    expect(lead_page).to_have_url(article_url)
    expect(lead_page.get_by_role("heading", name=title)).to_be_visible()
    expect(lead_page.get_by_role("link", name="Bearbeiten")).to_have_count(0)
    lead_page.get_by_role("link", name="Versionshistorie").click()
    expect(lead_page.get_by_role("heading", name="Versionshistorie")).to_be_visible()
    lead_page.goto(article_url)
    lead_page.get_by_role("link", name="Reaktivieren").click()
    lead_page.get_by_role("button", name="Reaktivieren").click()
    expect(row.get_by_test_id("editorial-column-link")).to_be_visible()
    assistant_page.goto(article_url)
    expect(assistant_page.get_by_role("heading", name=title)).to_be_visible()


def test_article_trash_approval_and_direct_modes(base_url, lead_page, authenticated_page):
    admin = authenticated_page
    admin.set_viewport_size({"width": 390, "height": 844})
    title = f"Papierkorb {uuid4().hex[:8]}"
    lead_page.goto(f"{base_url}/knowledge/new/")
    lead_page.locator('[name="artikel-titel"]').fill(title)
    lead_page.locator('[name="artikel-kategorie"]').select_option("ablaeufe")
    lead_page.locator('[name="artikel-inhalt"]').fill("Ablauf für das Team")
    lead_page.get_by_role("button", name="Veröffentlichen").click()
    expect(lead_page.get_by_role("heading", name=title)).to_be_visible()
    article_url = lead_page.url

    lead_page.get_by_role("link", name="Artikel löschen").click()
    lead_page.get_by_label("Begründung").fill("Der Ablauf wurde ersetzt.")
    lead_page.get_by_role("button", name="Löschantrag stellen").click()
    expect(lead_page.get_by_test_id("deletion-request-card").filter(has_text=title)).to_be_visible()
    assert lead_page.goto(article_url).status == 200

    admin.goto(f"{base_url}/deletion-requests/")
    admin.get_by_test_id("deletion-request-card").filter(has_text=title).get_by_role("link", name="Prüfen").click()
    admin.get_by_role("button", name="Genehmigen").click()
    assert lead_page.goto(article_url).status == 404

    admin.goto(f"{base_url}/knowledge/editorial/")
    admin.get_by_role("link", name="Papierkorb", exact=True).click()
    trash_row = admin.get_by_role("row").filter(has_text=title)
    expect(trash_row).to_be_visible()
    assert admin.locator("body").evaluate("el => el.scrollWidth") <= 390
    trash_row.get_by_role("button", name="Wiederherstellen").click()
    expect(admin).to_have_url(article_url)

    enter_sudo_mode(admin, base_url)
    settings_url = f"{base_url}/administration/settings/"
    admin.goto(settings_url)
    approval = admin.get_by_label("Artikel-Löschanträge im Vier-Augen-Prinzip")
    days = admin.get_by_label("Papierkorbfrist für Artikel (Tage)")
    save = admin.get_by_role("button", name="Speichern", exact=True)
    expect(approval).to_be_checked()
    original_days = days.input_value()
    try:
        approval.uncheck()
        days.fill("7")
        save.click()
        expect(admin.get_by_text("Einstellungen wurden gespeichert.")).to_be_visible()

        lead_page.goto(article_url)
        lead_page.get_by_role("link", name="Artikel löschen").click()
        lead_page.get_by_role("button", name="In den Papierkorb verschieben").click()
        assert lead_page.goto(article_url).status == 404

        admin.goto(f"{base_url}/knowledge/trash/")
        trash_row.get_by_role("link", name="Endgültig löschen").click()
        admin.get_by_role("button", name="Endgültig löschen").click()
        expect(admin).to_have_url(f"{base_url}/knowledge/trash/")
        expect(trash_row).to_have_count(0)
    finally:
        admin.goto(settings_url)
        approval.check()
        days.fill(original_days)
        save.click()
        expect(admin.get_by_text("Einstellungen wurden gespeichert.")).to_be_visible()


def test_article_hold_survives_disabling_new_holds(base_url, lead_page, assistant_page, authenticated_page):
    admin = authenticated_page
    admin.set_viewport_size({"width": 390, "height": 844})
    title = f"Legal Hold {uuid4().hex[:8]}"
    lead_page.goto(f"{base_url}/knowledge/new/")
    lead_page.locator('[name="artikel-titel"]').fill(title)
    lead_page.locator('[name="artikel-kategorie"]').select_option("ablaeufe")
    lead_page.locator('[name="artikel-inhalt"]').fill("Ablauf für das Team")
    lead_page.get_by_role("button", name="Veröffentlichen").click()
    expect(lead_page.get_by_role("heading", name=title)).to_be_visible()
    article_url = lead_page.url

    enter_sudo_mode(admin, base_url)
    admin.goto(f"{base_url}/privacy/")
    admin.get_by_role("link", name="Legal Holds", exact=True).click()
    overview_url = f"{base_url}/privacy/legal-holds/"
    expect(admin).to_have_url(overview_url)
    assert lead_page.goto(overview_url).status == 403
    admin.get_by_role("link", name="Legal Holds konfigurieren").click()
    settings_url = f"{base_url}/administration/settings/"
    switch = admin.get_by_label("Neue Holds für Knowledgebase-Artikel")
    save = admin.get_by_role("button", name="Speichern", exact=True)
    original = switch.is_checked()
    hold_url = article_url + "legal-hold/"
    hold_created = False
    try:
        switch.check()
        save.click()
        expect(admin.get_by_text("Einstellungen wurden gespeichert.")).to_be_visible()

        admin.goto(article_url)
        admin.get_by_role("link", name="Legal Hold setzen").press("Enter")
        admin.get_by_label("Begründung").fill("AZ 12")
        tomorrow = date.today() + timedelta(days=1)
        fill_date(admin, "[name='review_on']", tomorrow.isoformat())
        admin.get_by_role("button", name="Legal Hold setzen").click()
        expect(admin.get_by_role("heading", name="Aktiver Legal Hold")).to_be_visible()
        hold_created = True
        assert assistant_page.goto(article_url).status == 404
        assert lead_page.goto(hold_url).status == 403

        admin.goto(settings_url)
        switch.uncheck()
        save.click()
        expect(admin.get_by_text("Bestehende Legal Holds bleiben aktiv.", exact=False)).to_be_visible()
        admin.get_by_role("link", name="Legal Holds verwalten", exact=True).click()
        admin.locator("[data-filter-panel-toggle]").click()
        admin.get_by_label("Zieltyp").select_option("KnowledgeArticle")
        expect(admin).to_have_url(re.compile(r"[?&]target_type=KnowledgeArticle(?:&|$)"))
        expect(admin.get_by_role("table", name="Legal Holds")).to_be_visible()
        assert admin.locator("body").evaluate("el => el.scrollWidth") <= 390
        admin.locator(f'a[href="{hold_url.removeprefix(base_url)}"]').click()
        admin.locator('a[href*="?version="]').filter(has_text="Veröffentlicht").click()
        expect(admin.get_by_text(title, exact=True)).to_be_visible()
        assert admin.locator("body").evaluate("el => el.scrollWidth") <= 390

        admin.get_by_role("link", name="Zu den gesicherten Fassungen").click()
        admin.get_by_label("Begründung").fill("Verfahren abgeschlossen")
        admin.get_by_role("button", name="Legal Hold aufheben").click()
        expect(admin.get_by_text("Legal Hold wurde aufgehoben. Der Artikel liegt im Archiv.")).to_be_visible()
        hold_created = False
        assert assistant_page.goto(article_url).status == 404
        admin.goto(article_url)
        expect(admin.get_by_text("Archiviert", exact=True)).to_be_visible()
    finally:
        if hold_created:
            admin.goto(hold_url)
            dismiss = admin.get_by_role("button", name="Legal Hold aufheben")
            if dismiss.count():
                admin.get_by_label("Begründung").fill("Browsertest abgeschlossen")
                dismiss.click()
                expect(admin.get_by_text("Legal Hold wurde aufgehoben.", exact=False)).to_be_visible()
        admin.goto(settings_url)
        switch.set_checked(original)
        save.click()
        expect(admin.get_by_text("Einstellungen wurden gespeichert.")).to_be_visible()
