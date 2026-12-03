"""E2E des privaten Notizblocks (Refs #2935).

Im Browser belegbar ist nur der Weg durch die Oberflaeche: Markdown
schreiben, speichern, formatiert sehen — und dass ein zweites Konto unter
demselben Profillink einen leeren eigenen Block findet.
"""

import pytest
from playwright.sync_api import expect

pytestmark = pytest.mark.e2e


def test_staff_writes_markdown_and_another_account_sees_an_empty_note(base_url, staff_page, lead_page):
    staff_page.goto(f"{base_url}/account/")
    staff_page.get_by_test_id("profile-personal-note-link").click()
    expect(staff_page).to_have_url(f"{base_url}/notizen/")

    staff_page.locator("[data-testid='personal-note-text']").fill("# E2E-Titel\n\n- erster Punkt\n- zweiter Punkt")
    staff_page.locator("[data-testid='personal-note-save']").click()

    rendered = staff_page.locator("[data-testid='personal-note-rendered']")
    expect(rendered.locator("h1")).to_have_text("E2E-Titel")
    expect(rendered.locator("li")).to_have_count(2)

    lead_page.goto(f"{base_url}/notizen/")
    expect(lead_page.locator("[data-testid='personal-note-text']")).to_have_value("")
    expect(lead_page.locator("body")).not_to_contain_text("E2E-Titel")

    # Aufraeumen ueber die Oberflaeche: leer speichern loescht die Notiz.
    staff_page.locator("[data-testid='personal-note-edit']").click()
    staff_page.locator("[data-testid='personal-note-text']").fill("")
    staff_page.locator("[data-testid='personal-note-save']").click()
    expect(staff_page.locator("[data-testid='personal-note-text']")).to_have_value("")
