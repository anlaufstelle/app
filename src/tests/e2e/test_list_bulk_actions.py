"""Reviewed bulk flows first observed in the real browser with synthetic data."""

import json

import pytest
from playwright.sync_api import expect

from ._helpers import django_shell
from .test_event_list import filter_by

pytestmark = pytest.mark.e2e
PREFIX = "E2E Sammelaktion"


@pytest.fixture(scope="module")
def bulk_dataset(e2e_env):
    lines = django_shell(
        e2e_env,
        f"""
import json
from django.utils import timezone
from core.models import Case, Client, DocumentType, Event, Facility, User
facility = Facility.objects.get(name='Hauptstelle')
user = User.objects.get(username='miriam')
people = [Client.objects.create(facility=facility, created_by=user,
          pseudonym='{PREFIX} Person ' + name) for name in ('Alpha', 'Beta')]
basis = Client.objects.create(facility=facility, created_by=user, pseudonym='{PREFIX} Fallbasis')
cases = [Case.objects.create(facility=facility, created_by=user, client=basis,
         title='{PREFIX} Fall ' + name) for name in ('Alpha', 'Beta')]
doc = DocumentType.objects.create(facility=facility, name='{PREFIX} Kontakte')
events = [Event.objects.create(facility=facility, created_by=user, document_type=doc,
          is_anonymous=True, occurred_at=timezone.now()) for _ in range(2)]
print('DATA ' + json.dumps({{'event_type': str(doc.pk), 'events': [str(x.pk) for x in events],
      'people': [str(x.pk) for x in people], 'cases': [str(x.pk) for x in cases]}}))
""",
    )
    yield json.loads(next(line[5:] for line in lines if line.startswith("DATA ")))
    django_shell(
        e2e_env,
        f"""
from django.db import connection
from core.models import Case, Client, DeletionRequest, DocumentType, Event, EventHistory
people = Client.objects.filter(pseudonym__startswith='{PREFIX}')
DeletionRequest.objects.filter(target_id__in=people.values_list('pk', flat=True)).delete()
with connection.cursor() as cursor:
    cursor.execute('ALTER TABLE core_eventhistory DISABLE TRIGGER eventhistory_no_delete')
    try:
        EventHistory.objects.filter(event__document_type__name__startswith='{PREFIX}').delete()
        Event.objects.filter(document_type__name__startswith='{PREFIX}').delete()
    finally:
        cursor.execute('ALTER TABLE core_eventhistory ENABLE ALWAYS TRIGGER eventhistory_no_delete')
Case.objects.filter(title__startswith='{PREFIX}').delete()
people.delete()
DocumentType.objects.filter(name__startswith='{PREFIX}').delete()
""",
    )


def result_status(page, count=2):
    expect(page.locator("[role=status]").filter(has_text="ausgeführt")).to_contain_text(f"{count} ausgeführt")


def test_person_requests_and_second_reviewer(staff_page, lead_page, base_url, bulk_dataset):
    page = staff_page
    page.goto(base_url + "/clients/?q=" + PREFIX + " Person")
    page.locator("[data-list-bulk-master]:visible").check()
    expect(page.locator("[x-text=selectionCount]")).to_have_text("2")
    page.get_by_role("button", name="Auswahl prüfen", exact=True).click()
    expect(page.locator("h1")).to_contain_text("Löschantrag stellen")
    page.get_by_label("Begründung").fill("Synthetischer E2E-Test: doppelte Personen.")
    page.get_by_role("button", name="Löschantrag stellen", exact=True).click()
    result_status(page)
    page.get_by_role("link", name="Zurück zur Liste", exact=True).click()
    expect(page.get_by_test_id("client-row-deletion-pending-badge")).to_have_count(2)
    lead_page.goto(base_url + "/deletion-requests/")
    for name in ("Alpha", "Beta"):
        lead_page.get_by_test_id("deletion-request-card").filter(has_text=PREFIX + " Person " + name).locator(
            "[name=selected]"
        ).check()
    lead_page.locator("#bulk-deletion_requests-action").select_option("approve")
    lead_page.get_by_role("button", name="Auswahl prüfen", exact=True).click()
    lead_page.get_by_role("button", name="Genehmigen", exact=True).click()
    result_status(lead_page)
    page.goto(base_url + "/clients/?q=" + PREFIX + " Person")
    expect(page.get_by_test_id("client-row")).to_have_count(0)


def test_contact_delete_without_javascript(browser, staff_page, base_url, bulk_dataset):
    context = browser.new_context(java_script_enabled=False, storage_state=staff_page.context.storage_state())
    try:
        page = context.new_page()
        page.goto(base_url + "/events/?doc_type=" + bulk_dataset["event_type"])
        for identifier in bulk_dataset["events"]:
            page.locator(f"[data-list-bulk-item][value='{identifier}']").check()
        page.get_by_role("button", name="Auswahl prüfen", exact=True).click()
        page.get_by_label("Begründung").fill("Synthetischer E2E-Test: versehentliche Kontakte.")
        page.get_by_role("button", name="Löschen oder Löschantrag stellen", exact=True).click()
        result_status(page)
        page.get_by_role("link", name="Zurück zur Liste", exact=True).click()
        expect(page.locator("#event-table")).to_contain_text("Keine Ereignisse gefunden.")
    finally:
        context.close()


def test_case_mobile_selection_resets_after_filter(lead_page, base_url, bulk_dataset):
    page = lead_page
    page.goto(base_url + "/cases/?q=" + PREFIX + " Fall")
    page.locator("[data-list-bulk-master]:visible").check()
    expect(page.locator("[x-text=selectionCount]")).to_have_text("2")
    page.locator("#bulk-cases-action").select_option("close")
    page.get_by_role("button", name="Auswahl prüfen", exact=True).click()
    page.get_by_role("button", name="Fälle schließen", exact=True).click()
    result_status(page)
    page.get_by_role("link", name="Zurück zur Liste", exact=True).click()
    page.set_viewport_size({"width": 390, "height": 844})
    page.locator("[data-list-bulk-master]:visible").check()
    expect(page.locator("[x-text=selectionCount]")).to_have_text("2")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    filter_by(
        page,
        lambda: page.locator("#case-status").select_option("closed"),
        entity="case",
        expected={"status": ["closed"]},
    )
    expect(page.locator("[x-text=selectionCount]")).to_have_text("0")
