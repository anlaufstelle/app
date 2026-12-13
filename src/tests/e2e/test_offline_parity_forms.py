"""Abbrechen keeps the user's work path in online and offline forms (Refs #2989, #2986)."""

import pytest
from playwright.sync_api import expect

from ._offline_parity import (
    create_person,
    delete_person,
    expect_offline_shell,
    go_cold_offline,
    parity_context,
    take_person_offline,
)

pytestmark = pytest.mark.e2e


@pytest.mark.parametrize(
    ("path", "return_path", "form_id", "doctype"),
    [
        pytest.param("/events/new/", "/timeline/", "offline-event-create-form", True, id="contact"),
        pytest.param("/workitems/new/", "/workitems/", "offline-workitem-create-form", False, id="task"),
    ],
)
def test_cancel_returns_to_the_expected_work_path(browser, base_url, e2e_env, path, return_path, form_id, doctype):
    with parity_context(browser, base_url, e2e_env, width=390) as page:
        page.goto(f"{base_url}{path}", wait_until="domcontentloaded")
        expect_offline_shell(page, False)
        if doctype:
            page.locator("#id_document_type").select_option(label="Kontakt")
        else:
            page.locator("#id_title").fill("Online-Entwurf verwerfen")
        page.get_by_role("link", name="Abbrechen", exact=True).click()
        expect(page).to_have_url(f"{base_url}{return_path}")
        expect_offline_shell(page, False)

        go_cold_offline(page, base_url, path)
        form = page.get_by_test_id(form_id)
        expect(form).to_be_visible()
        if doctype:
            form.get_by_test_id("offline-event-create-doctype").select_option(label="Kontakt")
        else:
            form.locator('[data-wi-field="title"]').fill("Offline-Entwurf verwerfen")
        form.get_by_role("link", name="Abbrechen", exact=True).click()
        expect(page).to_have_url(f"{base_url}{return_path}")
        expect_offline_shell(page)
        assert not page.evaluate("async () => await window.offlineStore.hasUnsyncedData()")


def test_cancel_closes_offline_dossier_forms_and_keeps_the_person(browser, base_url, e2e_env):
    person = create_person(e2e_env)
    path = f"/clients/{person['pk']}/"
    try:
        with parity_context(browser, base_url, e2e_env, width=390) as page:
            take_person_offline(page, person["pk"])
            go_cold_offline(page, base_url, path)
            expect(page.get_by_test_id("offline-pseudonym")).to_have_text(person["pseudonym"])

            page.get_by_test_id("offline-new-event-btn").click()
            contact_form = page.get_by_test_id("offline-create-form")
            expect(contact_form).to_be_visible()
            contact_form.get_by_test_id("offline-create-doctype").select_option(label="Kontakt")
            contact_form.get_by_test_id("offline-create-cancel").click()
            expect(contact_form).to_be_hidden()
            expect(page).to_have_url(f"{base_url}{path}")
            expect(page.get_by_test_id("offline-new-event-btn")).to_be_visible()

            page.get_by_test_id("offline-new-workitem-btn").click()
            task_form = page.get_by_test_id("offline-wi-create-form")
            expect(task_form).to_be_visible()
            task_form.locator('[data-wi-field="title"]').fill("Aufgabenentwurf verwerfen")
            task_form.get_by_test_id("offline-wi-create-cancel").click()
            expect(task_form).to_be_hidden()
            expect(page).to_have_url(f"{base_url}{path}")
            expect(page.get_by_test_id("offline-new-workitem-btn")).to_be_visible()

            assert not page.evaluate("async () => await window.offlineStore.hasUnsyncedData()")
    finally:
        delete_person(e2e_env, person)
