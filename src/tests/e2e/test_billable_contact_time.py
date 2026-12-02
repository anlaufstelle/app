import re

import pytest
from playwright.sync_api import expect

from ._helpers import enter_sudo_mode
from .test_offline_create_shell_journeys import (
    _android_context,
    _cache_facility_bundle,
    _do_real_login,
    _go_offline,
    _open_plus_menu_and_navigate,
    _purge_offline,
    _shell,
    _wait_for_active_service_worker,
    _wait_until,
)

pytestmark = pytest.mark.e2e


@pytest.fixture
def billable_contact_type(e2e_env):
    pk, old_default, old_module = _shell(
        e2e_env,
        "from core.models import DocumentType, Settings;"
        " d = DocumentType.objects.get(facility__name='Hauptstelle', slug='kontakt');"
        " s = Settings.objects.get(facility=d.facility);"
        " print(d.pk, int(d.default_billable), int(s.feature_time_budget));"
        " DocumentType.objects.filter(pk=d.pk).update(default_billable=True);"
        " Settings.objects.filter(pk=s.pk).update(feature_time_budget=True)",
    )[-1].split()
    try:
        yield pk
    finally:
        _shell(
            e2e_env,
            "from core.models import DocumentType, Settings;"
            f" d = DocumentType.objects.get(pk={pk!r});"
            f" DocumentType.objects.filter(pk=d.pk).update(default_billable={bool(int(old_default))});"
            f" Settings.objects.filter(facility=d.facility).update(feature_time_budget={bool(int(old_module))})",
        )


def test_admin_can_remove_the_billable_type_default(authenticated_page, base_url, e2e_env, billable_contact_type):
    page = authenticated_page
    enter_sudo_mode(page, base_url)
    page.goto(f"{base_url}/config/document-types/new/", wait_until="domcontentloaded")
    entity = page.locator("#id_entity_type")
    checkbox = page.locator("#id_default_billable")
    expect(checkbox).to_be_visible()
    entity.select_option("case")
    expect(checkbox).not_to_be_visible()
    entity.select_option("event")
    expect(checkbox).to_be_enabled()
    expect(checkbox).to_be_visible()

    type_url = f"{base_url}/config/document-types/{billable_contact_type}/"
    page.goto(f"{type_url}edit/", wait_until="domcontentloaded")
    expect(checkbox).to_be_checked()
    checkbox.uncheck()
    page.locator("form:has(#id_default_billable) button[type='submit']").click()
    page.wait_for_url(type_url)
    assert (
        _shell(
            e2e_env,
            "from core.models import DocumentType;"
            f" print(DocumentType.objects.get(pk={billable_contact_type!r}).default_billable)",
        )[-1]
        == "False"
    )


def test_billable_create_and_edit(staff_page, base_url, e2e_env, billable_contact_type):
    page = staff_page
    page.goto(f"{base_url}/events/new/?document_type={billable_contact_type}", wait_until="domcontentloaded")
    checkbox = page.get_by_role("checkbox", name="Abrechenbar", exact=True)
    expect(checkbox).to_be_checked()
    checkbox.uncheck()
    page.locator("#event-submit-btn").click()
    page.wait_for_url(re.compile(r"/events/[0-9a-f-]+/$"))
    pk = page.url.rstrip("/").rsplit("/", 1)[-1]
    assert (
        _shell(e2e_env, f"from core.models import Event; print(Event.objects.get(pk={pk!r}).is_billable)")[-1]
        == "False"
    )

    page.goto(f"{page.url}edit/", wait_until="domcontentloaded")
    expect(checkbox).not_to_be_checked()
    checkbox.check()
    page.locator("#main-content form button[type=submit]").click()
    page.wait_for_url(re.compile(r"/events/[0-9a-f-]+/$"))
    assert (
        _shell(e2e_env, f"from core.models import Event; print(Event.objects.get(pk={pk!r}).is_billable)")[-1] == "True"
    )


def test_offline_billable_override_replays(browser, base_url, e2e_env, billable_contact_type):
    def count_override():
        return int(
            _shell(
                e2e_env,
                "from core.models import Event;"
                f" print(Event.objects.filter(document_type_id={billable_contact_type!r},"
                " is_billable=False, data_json__dauer=179).count())",
            )[-1]
        )

    context = _android_context(browser)
    page = context.new_page()
    try:
        _do_real_login(page, base_url)
        assert _cache_facility_bundle(page)["ok"]
        before = count_override()
        page.goto(f"{base_url}/", wait_until="domcontentloaded")
        _wait_for_active_service_worker(page)

        _go_offline(page)
        _open_plus_menu_and_navigate(page, "mobile-create-event")
        page.get_by_test_id("offline-event-create-doctype").select_option(value=billable_contact_type)
        checkbox = page.get_by_role("checkbox", name="Abrechenbar", exact=True)
        expect(checkbox).to_be_checked()
        checkbox.uncheck()
        page.get_by_test_id("offline-create-input-dauer").fill("179")
        page.get_by_test_id("offline-event-create-save").click()
        expect(page.get_by_test_id("offline-event-create-saved")).to_be_visible()
        assert count_override() == before

        context.set_offline(False)
        page.goto(f"{base_url}/", wait_until="domcontentloaded")
        _wait_until(lambda: count_override() == before + 1, desc="Offline-Abwahl serverseitig gespeichert")
    finally:
        _purge_offline(page)
        context.close()
