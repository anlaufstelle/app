import pytest
from playwright.sync_api import expect

pytestmark = pytest.mark.e2e


def test_event_date_picker_writes_local_label_and_iso(authenticated_page, base_url):
    page = authenticated_page
    page.add_init_script("HTMLInputElement.prototype.showPicker = function () { this.dataset.testOpened = 'true'; };")
    page.goto(base_url + "/events/new/", wait_until="domcontentloaded")
    label = page.get_by_role("button", name="Datum und Uhrzeit auswählen")
    label.click()
    control = page.locator("[data-app-date-control]").filter(has=label)
    picker = control.locator("[data-app-date-picker-input]")
    expect(picker).to_have_attribute("data-test-opened", "true")
    picker.evaluate("(input) => { input.value = '2026-11-19T12:30'; input.dispatchEvent(new Event('change')); }")
    expect(control.locator("[data-app-date-visible]")).to_have_value("19.11.2026 12:30")
    expect(page.locator('input[name="occurred_at"]')).to_have_value("2026-11-19T12:30")
