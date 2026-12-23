"""E2E-Tests: Direkte Schnellaktionen und persönliche Favoriten (Refs #2870)."""

import re

import pytest
from playwright.sync_api import expect

from tests.e2e._selectors import sidebar_items

pytestmark = pytest.mark.e2e


@pytest.mark.smoke
@pytest.mark.usefixtures("steady_shift")
class TestSidebarCreateButtons:
    """Anlage-Links im aufklappbaren Desktop-Menü."""

    def test_create_buttons_open_and_close_with_keyboard_and_pointer(self, authenticated_page, base_url):
        page = authenticated_page
        page.goto(f"{base_url}/timeline/", wait_until="domcontentloaded")
        trigger = page.get_by_test_id("sidebar-create-btn")
        dropdown = page.get_by_test_id("sidebar-create-dropdown")
        nav = page.get_by_test_id("nav-items")
        expect(dropdown).to_be_hidden()
        nav_position = nav.bounding_box()

        trigger.press("Enter")
        for kind in ("event", "client", "workitem", "case"):
            expect(dropdown.get_by_test_id(f"sidebar-create-{kind}")).to_be_visible()
        assert nav.bounding_box() == nav_position
        trigger.press("Tab")
        expect(dropdown.get_by_test_id("sidebar-create-event")).to_be_focused()
        page.keyboard.press("Escape")
        expect(dropdown).to_be_hidden()
        expect(trigger).to_be_focused()

        trigger.click()
        expect(dropdown).to_be_visible()
        page.get_by_role("heading", name="Zeitstrom", level=1, exact=True).click()
        expect(dropdown).to_be_hidden()

        page.set_viewport_size({"width": 800, "height": 350})
        trigger.click()
        order = dropdown.locator("select")
        order.focus()
        expect(order).to_be_in_viewport(ratio=1)
        expect(page.get_by_role("button", name="Abmelden", exact=True)).to_be_in_viewport(ratio=1)
        page.keyboard.press("Escape")
        expect(trigger).to_be_focused()
        expect(trigger).to_be_in_viewport(ratio=1)

    def test_aufgabe_navigates_to_workitem_create(self, authenticated_page, base_url):
        """Klick auf 'Aufgabe' in der Seitenleiste navigiert zur WorkItem-Erstellungsseite."""
        page = authenticated_page
        page.goto(f"{base_url}/", wait_until="domcontentloaded")

        page.get_by_test_id("sidebar-create-btn").click()
        page.get_by_test_id("sidebar-create-workitem").click()
        page.wait_for_url(re.compile(r"/workitems/new/"), timeout=10000)

        assert "/workitems/new/" in page.url

    def test_klient_navigates_to_client_create(self, authenticated_page, base_url):
        """Klick auf 'Person' in der Seitenleiste navigiert zur Personen-Erstellungsseite."""
        page = authenticated_page
        page.goto(f"{base_url}/", wait_until="domcontentloaded")

        page.get_by_test_id("sidebar-create-btn").click()
        page.get_by_test_id("sidebar-create-client").click()
        page.wait_for_url(re.compile(r"/clients/new/"), timeout=10000)

        assert "/clients/new/" in page.url


@pytest.mark.smoke
class TestOperativeNavOrder:
    """Operative Hauptnavigation: Zeitstrom -> Aufgaben -> Personen -> Faelle (Refs #1126)."""

    def test_desktop_sidebar_order(self, authenticated_page, base_url):
        """Aufgaben steht in der Desktop-Sidebar direkt unter Zeitstrom, vor Personen/Faellen."""
        page = authenticated_page
        page.goto(f"{base_url}/", wait_until="domcontentloaded")

        items = sidebar_items(page)
        items.first.wait_for(state="visible", timeout=10000)
        hrefs = items.evaluate_all("els => els.map(a => a.getAttribute('href'))")

        idx_zeitstrom = hrefs.index("/timeline/")
        idx_aufgaben = hrefs.index("/workitems/")
        idx_personen = hrefs.index("/clients/")
        idx_faelle = hrefs.index("/cases/")

        assert idx_zeitstrom < idx_aufgaben < idx_personen < idx_faelle


class TestQuickActionPins:
    """Explicit preferences take precedence without opening a form (Refs #2870)."""

    def test_multiple_pins_survive_reload_and_sort_changes(self, authenticated_page, base_url):
        page = authenticated_page
        page.goto(f"{base_url}/", wait_until="domcontentloaded")
        trigger = page.get_by_test_id("sidebar-create-btn")
        panel = page.get_by_test_id("sidebar-create-dropdown")
        trigger.click()
        task = panel.locator('[data-quick-create-pin="workitem"]')
        person = panel.locator('[data-quick-create-pin="client"]')
        task.click()
        person.click()
        assert page.url.rstrip("/") == base_url.rstrip("/")
        links = panel.locator("[data-quick-create-row] a")
        for mode in ("fixed", "recent", "smart"):
            panel.locator("select").select_option(mode)
            expect(links.nth(0)).to_have_attribute("data-quick-create-action", "workitem")
            expect(links.nth(1)).to_have_attribute("data-quick-create-action", "client")
        page.reload(wait_until="domcontentloaded")
        expect(panel).to_be_hidden()
        trigger.click()
        expect(task).to_have_attribute("aria-pressed", "true")
        expect(person).to_have_attribute("aria-pressed", "true")
        person.click()
        expect(person).to_have_attribute("aria-pressed", "false")

    def test_pin_keeps_keyboard_focus_and_accessible_name(self, authenticated_page, base_url):
        page = authenticated_page
        page.goto(f"{base_url}/", wait_until="domcontentloaded")
        page.get_by_test_id("sidebar-create-btn").click()
        pin = page.get_by_test_id("sidebar-create-dropdown").locator('[data-quick-create-pin="case"]')
        pin.wait_for(state="visible")
        label = pin.get_attribute("aria-label")
        pin.focus()
        pin.press("Enter")
        expect(pin).to_have_attribute("aria-pressed", "true")
        expect(pin).to_be_focused()
        expect(pin).to_have_attribute("aria-label", label)
        pin.press("Space")
        expect(pin).to_have_attribute("aria-pressed", "false")
        expect(pin).to_be_focused()
