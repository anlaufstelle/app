"""Browser smoke tests for the role-specific entry points under ``/start/``."""

from __future__ import annotations

import pytest
from playwright.sync_api import expect

from ._helpers import SEED_PASSWORD, tally_tile, wait_until_htmx_bound

pytestmark = pytest.mark.e2e


class TestRoleDashboardLanding:
    """Smoke pro Rolle: wo landet ``/start/``?"""

    @pytest.mark.smoke
    def test_staff_start_renders_the_operational_dashboard(self, staff_page, base_url):
        staff_page.goto(f"{base_url}/start/")
        expect(staff_page.get_by_test_id("operational-dashboard")).to_be_visible()
        expect(staff_page.get_by_test_id("dashboard-feed")).to_be_visible()
        expect(staff_page.get_by_test_id("dashboard-handover")).to_be_visible()
        expect(staff_page.get_by_test_id("dashboard-tasks")).to_be_visible()

        tally_kpi = staff_page.get_by_test_id("zeitstrom-kpi-tally")
        before = int(tally_kpi.get_attribute("data-count"))
        tile = tally_tile(staff_page, "Kontakt")
        wait_until_htmx_bound(staff_page, tile.locator("form"))
        tile.locator('button[data-testid^="tally-increment-"]').click()
        expect(staff_page).to_have_url(f"{base_url}/start/")
        expect(tally_kpi).to_have_attribute("data-count", str(before + 1))
        undo = staff_page.get_by_test_id("tally-undo")
        wait_until_htmx_bound(staff_page, undo.locator("xpath=ancestor::form"))
        undo.click()
        expect(tally_kpi).to_have_attribute("data-count", str(before))

    @pytest.mark.smoke
    def test_assistant_start_renders_the_operational_dashboard(self, assistant_page, base_url):
        assistant_page.goto(f"{base_url}/start/")
        expect(assistant_page.get_by_test_id("operational-dashboard")).to_be_visible()

    @pytest.mark.smoke
    def test_lead_dashboard_renders(self, lead_page, base_url):
        page = lead_page
        page.goto(f"{base_url}/start/")
        page.wait_for_load_state("domcontentloaded")

        expect(page.locator("h1")).to_contain_text("Leitungs-Arbeitszentrale")
        expect(page.locator("[data-testid='lead-dashboard-cards']")).to_be_visible()
        expect(page.locator("[data-testid='card-deletion-requests']")).to_be_visible()
        expect(page.locator("[data-testid='card-retention-proposals']")).to_be_visible()
        expect(page.locator("[data-testid='card-last-snapshot']")).to_be_visible()
        # Refs #1759: Die Legal-Holds-Kachel verlinkte eine super_admin-only-Seite
        # (``SystemAuditMixin``) — für die Leitung endete der Klick im 403 (#1735-
        # Guard). Da super_admin nie dieses Template sieht, war die Kachel fuer
        # jede Rolle tot und ist seit #1759 vollstaendig entfernt (nicht nur
        # geguardet).
        expect(page.locator("[data-testid='card-legal-holds']")).to_have_count(0)

    @pytest.mark.smoke
    def test_facility_admin_can_open_verwaltung_from_the_dashboard(self, authenticated_page, base_url):
        page = authenticated_page
        page.goto(f"{base_url}/start/")
        expect(page).to_have_url(f"{base_url}/start/")
        expect(page.get_by_test_id("operational-dashboard")).to_be_visible()
        page.get_by_test_id("nav-verwaltung").click()
        expect(page).to_have_url(f"{base_url}/verwaltung/")

        expect(page.locator("[data-testid='subnav-verwaltung']")).to_be_visible()
        expect(page.locator("[data-testid='card-users-without-mfa']")).to_be_visible()
        expect(page.locator("[data-testid='card-settings-warnings']")).to_be_visible()

    @pytest.mark.smoke
    def test_super_admin_start_redirects_to_system(self, super_admin_page, base_url):
        """Systemadministration: /start/ leitet in den Systembereich (Entscheid F5).

        Die Kennzahlen der frueheren System-Arbeitszentrale stehen dort als
        Karte „Audit-Aktivitaet (24 h)".
        """
        page = super_admin_page
        page.goto(f"{base_url}/start/")
        page.wait_for_url(f"{base_url}/system/")

        expect(page.locator("[data-testid='system-audit-activity-card']")).to_be_visible()
        expect(page.locator("[data-testid='card-audit-events']")).to_be_visible()
        expect(page.locator("[data-testid='card-critical-events']")).to_be_visible()


class TestNavLinkDashboard:
    """Operative Startseite und Arbeitszentrale der Leitung in der Navigation."""

    @pytest.mark.smoke
    def test_nav_link_visible_for_lead_and_navigates(self, lead_page, base_url):
        page = lead_page
        page.goto(f"{base_url}/")
        page.wait_for_load_state("domcontentloaded")

        nav_link = page.locator("[data-testid='nav-dashboard']").first
        expect(nav_link).to_be_visible()
        nav_link.click()
        page.wait_for_url(f"{base_url}/start/")
        expect(page.locator("[data-testid='lead-dashboard-cards']")).to_be_visible()

    @pytest.mark.smoke
    def test_staff_can_open_startseite_from_zeitstrom(self, staff_page, base_url):
        staff_page.goto(f"{base_url}/")
        expect(staff_page.get_by_test_id("zeitstrom-head")).to_be_visible()

        nav = staff_page.get_by_role("navigation", name="Hauptnavigation")
        expect(nav.get_by_test_id("nav-dashboard")).to_have_count(0)
        nav.get_by_test_id("nav-start").click()
        staff_page.wait_for_url(f"{base_url}/start/")
        expect(staff_page.get_by_test_id("operational-dashboard")).to_be_visible()

    @pytest.mark.smoke
    def test_facility_admin_start_is_the_first_desktop_sidebar_link(self, authenticated_page, base_url):
        page = authenticated_page
        page.goto(f"{base_url}/")
        nav = page.get_by_test_id("nav-items")
        first = nav.get_by_role("link").first
        expect(first).to_have_text("Startseite")
        expect(first).to_have_attribute("href", "/start/")

        first.click()
        expect(page).to_have_url(f"{base_url}/start/")
        expect(page.get_by_test_id("operational-dashboard")).to_be_visible()
        expect(first).to_have_attribute("aria-current", "page")


@pytest.mark.smoke
def test_personal_dashboard_after_login_and_reset(browser, base_url):
    context = browser.new_context(locale="de-DE", java_script_enabled=False)
    try:
        page = context.new_page()
        page.goto(f"{base_url}/")
        expect(page).to_have_url(f"{base_url}/login/")
        page.locator('input[name="username"]').fill("admin")
        page.locator('input[name="password"]').fill(SEED_PASSWORD)
        page.locator('#login-form button[type="submit"]').click()
        expect(page).to_have_url(f"{base_url}/start/")
        widgets = page.locator("[data-dashboard-widget]")
        expect(widgets.first).to_have_attribute("data-dashboard-widget", "metrics")

        page.get_by_test_id("dashboard-edit-layout").click()
        editor = page.get_by_test_id("dashboard-layout-editor")
        editor.locator('input[name="visible"][value="feed"]').uncheck()
        editor.locator('button[value="up:tally"]').click()
        expect(editor.locator("[data-widget-key]").first).to_have_attribute("data-widget-key", "tally")
        editor.get_by_role("button", name="Speichern").click()
        expect(widgets.first).to_have_attribute("data-dashboard-widget", "tally")
        expect(page.get_by_test_id("dashboard-feed")).to_have_count(0)

        page.set_viewport_size({"width": 390, "height": 844})
        page.reload()
        expect(widgets.first).to_have_attribute("data-dashboard-widget", "tally")
        expect(page.get_by_test_id("dashboard-feed")).to_have_count(0)
        page.get_by_test_id("dashboard-edit-layout").click()
        editor.get_by_role("button", name="Rollenstandard wiederherstellen").click()
        expect(widgets.first).to_have_attribute("data-dashboard-widget", "metrics")
        expect(page.get_by_test_id("dashboard-feed")).to_be_visible()
    finally:
        context.close()
