"""Browser smoke tests for the role-specific entry points under ``/start/``."""

from __future__ import annotations

import re
from uuid import uuid4

import pytest
from playwright.sync_api import expect

from ._helpers import SEED_PASSWORD, django_shell, tally_tile, wait_until_htmx_bound

pytestmark = pytest.mark.e2e

_DELETE_ARTICLE_TYPE = """
from core.models import DocumentType, KnowledgeArticle, QuickTemplate
types = DocumentType.objects.filter(entity_type="knowledge", name={name!r})
QuickTemplate.objects.filter(document_type__in=types).delete()
KnowledgeArticle.objects.filter(document_type__in=types).delete()
types.delete()
print("LEFT|" + str(DocumentType.objects.filter(entity_type="knowledge", name={name!r}).count()))
"""


def test_quick_template_blocks_can_be_enabled_independently(base_url, config_editor_page, e2e_env):
    page = config_editor_page
    page.set_viewport_size({"width": 390, "height": 844})
    name = f"Checkliste {uuid4().hex[:8]}"
    try:
        page.goto(f"{base_url}/config/document-types/new/")
        page.locator('[name="name"]').fill(name)
        page.get_by_role("combobox", name="Entitätstyp").select_option("knowledge")
        page.get_by_role("button", name="Anlegen", exact=True).click()
        expect(page.get_by_role("heading", name=name, exact=True)).to_be_visible()
        type_id = page.url.rstrip("/").rsplit("/", 1)[-1]

        page.goto(f"{base_url}/config/quick-templates/new/")
        page.locator('select[name="document_type"]').select_option(type_id)
        page.get_by_role("button", name="Weiter", exact=True).click()
        page.locator('[name="name"]').fill(name)
        page.locator('[name="value-artikel-titel"]').fill("Team-Checkliste")
        page.locator('[name="value-artikel-kategorie"]').select_option("checklisten")
        body = "## Vorbereitung\n\n- Aufgabe prüfen"
        page.locator('[name="value-artikel-inhalt"]').fill(body)
        page.get_by_role("button", name="Anlegen", exact=True).click()
        expect(page.get_by_role("link", name=name)).to_be_visible()

        edit_dashboard = f"{base_url}/start/customize/"
        try:
            page.goto(edit_dashboard)
            contacts = page.get_by_role("checkbox", name="Schnellvorlagen Kontakte", exact=True)
            articles = page.get_by_role("checkbox", name="Schnellvorlagen Artikel", exact=True)
            contacts.uncheck()
            articles.check()
            page.get_by_role("button", name="Speichern", exact=True).click()
            expect(page.get_by_test_id("dashboard-quick-templates")).to_have_count(0)
            panel = page.get_by_test_id("dashboard-quick-templates-articles")
            panel.get_by_role("link", name=name).press("Enter")
            expect(page.locator('[name="artikel-titel"]')).to_have_value("Team-Checkliste")
            expect(page.locator('[name="artikel-inhalt"]')).to_have_value(body)

            page.goto(edit_dashboard)
            contacts.check()
            articles.uncheck()
            page.get_by_role("button", name="Speichern", exact=True).click()
            expect(page.get_by_test_id("dashboard-quick-templates")).to_be_visible()
            expect(panel).to_have_count(0)
            page.goto(f"{base_url}/knowledge/new/")
            chooser = page.locator("[data-quick-template-choices]")
            link = chooser.get_by_role("link", name=name)
            expect(link).to_be_visible()
            assert chooser.bounding_box()["y"] < page.locator("form[data-quick-template-form]").bounding_box()["y"]
            link.click()
            title = page.locator('[name="artikel-titel"]')
            article_body = page.locator('[name="artikel-inhalt"]')
            expect(title).to_have_value("Team-Checkliste")
            title.fill("")
            article_body.fill("## Eigener Text")
            page.get_by_role("button", name="Entwurf speichern", exact=True).click()
            expect(chooser).to_have_attribute("data-quick-template-preserve-input", "")
            expect(link).to_have_attribute("target", "_blank")
            with page.expect_popup() as popup:
                link.click()
            expect(popup.value.locator('[name="artikel-titel"]')).to_have_value("Team-Checkliste")
            expect(article_body).to_have_value("## Eigener Text")
            popup.value.close()
        finally:
            # The layout is stored per user and shared with later tests: restore the role default.
            page.goto(edit_dashboard)
            page.get_by_role("button", name="Rollenstandard wiederherstellen").click()
            expect(page.get_by_test_id("dashboard-quick-templates")).to_be_visible()
    finally:
        # Otherwise the article type stays active in the worker database, and a second
        # article type adds the type choice to every later article form.
        assert "LEFT|0" in django_shell(e2e_env, _DELETE_ARTICLE_TYPE.format(name=name))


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
    def test_contact_quick_template_opens_prefilled_form_on_mobile(self, staff_page, base_url):
        staff_page.set_viewport_size({"width": 390, "height": 840})
        staff_page.goto(f"{base_url}/start/")
        templates = staff_page.get_by_test_id("dashboard-quick-templates")
        expect(templates).to_be_visible()
        link = templates.get_by_test_id("dashboard-quick-template").first
        expect(link).to_be_visible()
        link.click()
        expect(staff_page.get_by_test_id("template-remove-link")).to_be_visible()

    @pytest.mark.smoke
    def test_staff_can_pin_and_open_a_saved_filter_on_the_mobile_dashboard(self, staff_page, base_url):
        page = staff_page
        page.set_viewport_size({"width": 390, "height": 840})
        page.goto(f"{base_url}/saved-filters/events/new/?mine=1")
        page.get_by_label("Name").fill("Meine Kontakte für die Startseite")
        page.get_by_role("button", name="Filter speichern", exact=True).click()
        expect(page).to_have_url(re.compile(r"/events/\?.*mine=1"))

        page.goto(f"{base_url}/start/")
        for widget in ("my-reminders", "pinned-views", "recently-edited", "critical-events"):
            expect(page.get_by_test_id(f"dashboard-{widget}")).to_be_visible()
        pins = page.get_by_test_id("dashboard-pinned-views")
        pins.get_by_role("link", name="Ereignisse", exact=True).click()
        manage = page.get_by_role("link", name="Meine Kontakte für die Startseite verwalten")
        manage.click()
        page.get_by_role("button", name="Auf der Startseite anheften").click()
        expect(page.get_by_role("button", name="Von der Startseite lösen")).to_be_visible()

        page.goto(f"{base_url}/start/")
        pin = pins.get_by_role("link", name="Meine Kontakte für die Startseite")
        pin.click()
        expect(page).to_have_url(re.compile(r"/events/\?.*mine=1"))
        page.goto(f"{base_url}/start/")
        pins.get_by_role("link", name="Ereignisse", exact=True).click()
        manage.click()
        page.get_by_role("button", name="Von der Startseite lösen").click()
        expect(page.get_by_role("button", name="Auf der Startseite anheften")).to_be_visible()
        page.goto(f"{base_url}/start/")
        expect(pin).to_have_count(0)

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
        expect(page).to_have_url(f"{base_url}/administration/")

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
        page.goto(f"{base_url}/timeline/")
        page.wait_for_load_state("domcontentloaded")

        nav_link = page.locator("[data-testid='nav-dashboard']").first
        expect(nav_link).to_be_visible()
        nav_link.click()
        page.wait_for_url(f"{base_url}/")
        expect(page.locator("[data-testid='lead-dashboard-cards']")).to_be_visible()

    @pytest.mark.smoke
    def test_staff_can_open_startseite_from_zeitstrom(self, staff_page, base_url):
        staff_page.goto(f"{base_url}/timeline/")
        expect(staff_page.get_by_test_id("zeitstrom-head")).to_be_visible()

        nav = staff_page.get_by_role("navigation", name="Hauptnavigation")
        expect(nav.get_by_test_id("nav-dashboard")).to_have_count(0)
        nav.get_by_test_id("nav-start").click()
        staff_page.wait_for_url(f"{base_url}/")
        expect(staff_page.get_by_test_id("operational-dashboard")).to_be_visible()

    @pytest.mark.smoke
    def test_facility_admin_start_is_the_first_desktop_sidebar_link(self, authenticated_page, base_url):
        page = authenticated_page
        page.goto(f"{base_url}/timeline/")
        nav = page.get_by_test_id("nav-items")
        first = nav.get_by_role("link").first
        expect(first).to_have_text("Startseite")
        expect(first).to_have_attribute("href", "/")

        first.click()
        expect(page).to_have_url(f"{base_url}/")
        expect(page.get_by_test_id("operational-dashboard")).to_be_visible()
        expect(first).to_have_attribute("aria-current", "page")


@pytest.mark.smoke
@pytest.mark.parametrize("role_page", ["staff_page", "assistant_page", "authenticated_page"])
@pytest.mark.parametrize("viewport", [{"width": 1440, "height": 900}, {"width": 390, "height": 844}])
def test_feed_sits_directly_below_the_tally(request, base_url, role_page, viewport):
    """Refs #3684: figures, tally and feed open the page as full rows, measured on screen."""
    page = request.getfixturevalue(role_page)
    page.set_viewport_size(viewport)
    page.goto(f"{base_url}/start/")
    expect(page.get_by_test_id("dashboard-feed")).to_be_visible()

    boxes = page.locator("[data-dashboard-widget]").evaluate_all(
        """nodes => nodes.map(node => {
            const box = node.getBoundingClientRect();
            const {left, right, top, bottom} = box;
            return {key: node.dataset.dashboardWidget, left, right, top, bottom};
        })"""
    )
    by_position = sorted(boxes, key=lambda box: (box["top"], box["left"]))
    assert [box["key"] for box in by_position[:3]] == ["metrics", "tally", "feed"]
    metrics, tally, feed = by_position[:3]
    assert metrics["bottom"] <= tally["top"]
    assert 0 <= feed["top"] - tally["bottom"] <= 40
    assert abs(feed["left"] - tally["left"]) <= 1 and abs(feed["right"] - tally["right"]) <= 1
    assert all(box["top"] >= feed["bottom"] for box in by_position[3:])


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
        expect(page).to_have_url(f"{base_url}/")
        widgets = page.locator("[data-dashboard-widget]")
        expect(widgets.first).to_have_attribute("data-dashboard-widget", "metrics")

        page.get_by_test_id("dashboard-edit-layout").click()
        editor = page.get_by_test_id("dashboard-layout-editor")
        editor.locator('input[name="visible"][value="feed"]').uncheck()
        expect(editor.locator('input[name="visible"][value="bans"]')).not_to_be_checked()
        editor.locator('button[value="up:tally"]').click()
        expect(editor.locator("[data-widget-key]").nth(1)).to_have_attribute("data-widget-key", "tally")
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
