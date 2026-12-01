"""E2E-Tests: Dashboard, globale Suche, Neu-Dropdown.

Refs #386 — Frontend-Redesign.
"""

import pytest
from playwright.sync_api import expect

pytestmark = pytest.mark.e2e


class TestDashboardStartseite:
    """The role start page lives at /, the Zeitstrom at /timeline/ (Refs #2991)."""

    @pytest.mark.smoke
    def test_home_address_opens_the_start_page(self, authenticated_page, base_url):
        page = authenticated_page
        page.goto(f"{base_url}/")
        expect(page.get_by_test_id("operational-dashboard")).to_be_visible()
        expect(page.locator("main#main-content h1")).to_have_text("Startseite")
        assert page.url == f"{base_url}/"

    @pytest.mark.smoke
    def test_zeitstrom_has_its_own_address(self, authenticated_page, base_url):
        page = authenticated_page
        page.goto(f"{base_url}/timeline/")
        expect(page.locator("main#main-content h1")).to_have_text("Zeitstrom")


class TestGlobalSearch:
    """Globale Suche in der Sidebar."""

    @pytest.mark.smoke
    def test_search_input_visible(self, authenticated_page):
        page = authenticated_page
        search_input = page.locator("[data-testid='global-search-input']")
        assert search_input.is_visible()

    @pytest.mark.smoke
    def test_search_returns_results(self, authenticated_page):
        page = authenticated_page
        search_input = page.locator("[data-testid='global-search-input']")
        search_input.click()
        search_input.press_sequentially("Stern", delay=50)

        # Der Results-Container wird bereits vor dem HTMX-Fetch sichtbar
        # — warten bis der konkrete Treffer im Dropdown steht.
        results = page.locator("[data-testid='global-search-results']")
        results.wait_for(state="visible", timeout=5000)
        expect(results).to_contain_text("Stern-42", timeout=5000)

    def test_search_all_results_link(self, authenticated_page, base_url):
        page = authenticated_page
        page.goto(f"{base_url}/")
        page.wait_for_load_state("domcontentloaded")
        search_input = page.locator("[data-testid='global-search-input']")
        search_input.click()
        search_input.press_sequentially("Stern", delay=50)

        results = page.locator("[data-testid='global-search-results']")
        results.wait_for(state="visible", timeout=5000)
        link = results.locator("a:has-text('Alle Ergebnisse anzeigen')")
        link.wait_for(state="visible", timeout=5000)
        assert link.is_visible()

    def test_full_search_page_still_works(self, authenticated_page, base_url):
        page = authenticated_page
        page.goto(f"{base_url}/search/?q=Stern")
        page.wait_for_load_state("domcontentloaded")
        assert "Stern-42" in page.content()


class TestQuickCreateActions:
    """Aufklappbare Schnellaktionen mit rollenbasierter Auswahl (Refs #2870)."""

    def test_staff_sees_all_create_options(self, staff_page, base_url):
        page = staff_page
        page.goto(f"{base_url}/")
        page.wait_for_load_state("domcontentloaded")

        page.get_by_test_id("sidebar-create-btn").click()
        dropdown = page.get_by_test_id("sidebar-create-dropdown")

        text = dropdown.inner_text()
        assert "Kontakt" in text
        assert "Person" in text
        assert "Aufgabe" in text
        assert "Fall" in text

    def test_assistant_sees_only_kontakt(self, assistant_page, base_url):
        page = assistant_page
        page.goto(f"{base_url}/")
        page.wait_for_load_state("domcontentloaded")

        page.get_by_test_id("sidebar-create-btn").click()
        dropdown = page.get_by_test_id("sidebar-create-dropdown")

        text = dropdown.inner_text()
        assert "Kontakt" in text
        assert "Klientel" not in text
        assert "Aufgabe" not in text
        assert "Fall" not in text
