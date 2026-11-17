"""Browser flows observed manually before these regression tests were written."""

import json
from urllib.parse import urlencode

import pytest
from playwright.sync_api import expect

from ._helpers import django_shell

pytestmark = pytest.mark.e2e
PREFIX = "E2E Feldfilter"


@pytest.fixture(scope="module")
def field_dataset(e2e_env):
    lines = django_shell(
        e2e_env,
        f"""
import json
from core.models import Case, Client, DocumentType, DocumentTypeField, Event, Facility, FieldTemplate, User
from django.utils import timezone
facility = Facility.objects.get(name='Hauptstelle')
user = User.objects.get(username='miriam')
person = Client.objects.create(facility=facility, pseudonym='{PREFIX} Person', created_by=user)
event_type = DocumentType.objects.create(facility=facility, name='{PREFIX} Kontakt')
case_type = DocumentType.objects.create(facility=facility, name='{PREFIX} Fall', entity_type='case')
flag = FieldTemplate.objects.create(facility=facility, name='{PREFIX} Aktiv', field_type='boolean')
number = FieldTemplate.objects.create(facility=facility, name='{PREFIX} Dauer', field_type='number')
for doc in (event_type, case_type):
    for field in (flag, number):
        DocumentTypeField.objects.create(document_type=doc, field_template=field)
yes = Case.objects.create(facility=facility, client=person, title='{PREFIX} Ja', document_type=case_type,
                         created_by=user, data_json={{flag.slug: True}})
no = Case.objects.create(facility=facility, client=person, title='{PREFIX} Nein', document_type=case_type,
                        created_by=user, data_json={{flag.slug: False}})
for case, active in ((yes, True), (no, False)):
    Event.objects.create(facility=facility, client=person, case=case, document_type=event_type,
                         occurred_at=timezone.now(), created_by=user,
                         data_json={{flag.slug: active, number.slug: 15 if active else 45}})
print('DATA ' + json.dumps({{'event_type': str(event_type.pk), 'case_type': str(case_type.pk),
                           'flag': flag.slug, 'number': number.slug}}))
""",
    )
    yield json.loads(next(line[5:] for line in lines if line.startswith("DATA ")))
    django_shell(
        e2e_env,
        f"""
from django.db import connection
from core.models import Case, Client, DocumentType, Event, EventHistory, FieldTemplate
with connection.cursor() as cursor:
    cursor.execute('ALTER TABLE core_eventhistory DISABLE TRIGGER eventhistory_no_delete')
    try:
        EventHistory.objects.filter(event__document_type__name__startswith='{PREFIX}').delete()
        Event.objects.filter(document_type__name__startswith='{PREFIX}').delete()
    finally:
        cursor.execute('ALTER TABLE core_eventhistory ENABLE ALWAYS TRIGGER eventhistory_no_delete')
Case.objects.filter(title__startswith='{PREFIX}').delete()
DocumentType.objects.filter(name__startswith='{PREFIX}').delete()
FieldTemplate.objects.filter(name__startswith='{PREFIX}').delete()
Client.objects.filter(pseudonym__startswith='{PREFIX}').delete()
""",
    )


def test_contact_type_swap_chip_history_and_empty(staff_page, base_url, field_dataset):
    page, data = staff_page, field_dataset
    page.goto(base_url + "/events/")
    page.locator("#event-doc_type").select_option(data["event_type"])
    yes = page.locator(f"#f-{data['flag']}-yes")
    expect(yes).to_be_visible()
    yes.check()
    page.locator("#event-submit").click()
    chip = page.get_by_role("link", name=f"Filter entfernen: {PREFIX} Aktiv: Ja", exact=True)
    expect(chip).to_be_visible()
    chip.click()
    expect(page.locator(f"#f-{data['flag']}-all")).to_be_checked()
    page.go_back(wait_until="domcontentloaded")
    expect(page.locator(f"#f-{data['flag']}-yes")).to_be_checked()
    page.locator(f"#f-{data['number']}-lower").fill("1000")
    page.locator("#event-submit").click()
    expect(page.locator("#event-table")).to_contain_text("Keine Kontakte gefunden.")
    page.get_by_role("link", name=f"Filter entfernen: Typ: {PREFIX} Kontakt", exact=True).click()
    expect(page.locator(f"#f-{data['flag']}-yes")).to_have_count(0)


def test_cases_matching_contact_keyboard_and_mobile(staff_page, base_url, field_dataset):
    page, data = staff_page, field_dataset
    query = urlencode({"doc_type": data["case_type"], "e.doc_type": data["event_type"], f"e.f.{data['flag']}": "1"})
    page.goto(base_url + "/cases/?" + query)
    expect(page.locator("#case-table")).to_contain_text(PREFIX + " Ja")
    expect(page.locator("#case-table")).not_to_contain_text(PREFIX + " Nein")
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.locator(f"#e-f-{data['flag']}-no").focus()
    page.keyboard.press("Space")
    page.locator("#case-filters button[type=submit]").click()
    expect(page.locator("#case-table")).to_contain_text(PREFIX + " Nein")
    expect(page.locator("#case-table")).not_to_contain_text(PREFIX + " Ja")


def test_contact_filters_work_without_javascript(browser, staff_page, base_url, field_dataset):
    data = field_dataset
    context = browser.new_context(java_script_enabled=False, storage_state=staff_page.context.storage_state())
    try:
        page = context.new_page()
        page.goto(base_url + "/events/?" + urlencode({"doc_type": data["event_type"]}))
        page.locator(f"#f-{data['flag']}-yes").check()
        page.locator("#event-submit").click()
        expect(page.locator(f"#f-{data['flag']}-yes")).to_be_checked()
        expect(page.get_by_role("link", name=f"Filter entfernen: {PREFIX} Aktiv: Ja", exact=True)).to_be_visible()
    finally:
        context.close()
