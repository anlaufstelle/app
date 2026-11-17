"""Browser flows observed manually before these regression tests were written."""

import json
from urllib.parse import urlencode

import pytest
from playwright.sync_api import expect

from ._helpers import django_shell
from .test_event_list import filter_by, open_filter_panel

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
person_type = DocumentType.objects.create(facility=facility, name='{PREFIX} Profil', entity_type='client')
flag = FieldTemplate.objects.create(facility=facility, name='{PREFIX} Aktiv', field_type='boolean')
number = FieldTemplate.objects.create(facility=facility, name='{PREFIX} Dauer', field_type='number')
for doc in (event_type, case_type, person_type):
    for field in (flag, number):
        DocumentTypeField.objects.create(document_type=doc, field_template=field)
person.document_type = person_type
person.data_json = {{flag.slug: True, number.slug: 15}}
person.save()
other = Client.objects.create(facility=facility, pseudonym='{PREFIX} Ohne passenden Kontakt', created_by=user,
                              document_type=person_type, data_json={{flag.slug: True, number.slug: 45}})
Event.objects.create(facility=facility, client=other, document_type=event_type, occurred_at=timezone.now(),
                     created_by=user, data_json={{flag.slug: False}})
yes = Case.objects.create(facility=facility, client=person, title='{PREFIX} Ja', document_type=case_type,
                         created_by=user, data_json={{flag.slug: True}})
no = Case.objects.create(facility=facility, client=person, title='{PREFIX} Nein', document_type=case_type,
                        created_by=user, data_json={{flag.slug: False}})
for case, active in ((yes, True), (no, False)):
    Event.objects.create(facility=facility, client=person, case=case, document_type=event_type,
                         occurred_at=timezone.now(), created_by=user,
                         data_json={{flag.slug: active, number.slug: 15 if active else 45}})
switch = FieldTemplate.objects.create(facility=facility, name='{PREFIX} Unternehmen', field_type='select',
          is_encrypted=False, options_json=[{{'slug': 'suchmarker', 'label': 'Markerfirma'}}])
DocumentTypeField.objects.create(document_type=event_type, field_template=switch)
switch_event = Event.objects.create(facility=facility, document_type=event_type, created_by=user,
               is_anonymous=True, occurred_at=timezone.now(), data_json={{switch.slug: 'suchmarker'}})
print('DATA ' + json.dumps({{'event_type': str(event_type.pk), 'case_type': str(case_type.pk),
                           'person_type': str(person_type.pk),
                           'flag': flag.slug, 'number': number.slug, 'switch_field': str(switch.pk),
                           'switch_slug': switch.slug, 'switch_event': str(switch_event.pk)}}))
""",
    )
    yield json.loads(next(line[5:] for line in lines if line.startswith("DATA ")))
    django_shell(
        e2e_env,
        f"""
from django.db import connection
from core.models import Case, Client, DocumentType, Event, EventHistory, FieldTemplate, SavedListFilter
from core.services.saved_list_filters import saved_filter_name
with connection.cursor() as cursor:
    cursor.execute('ALTER TABLE core_eventhistory DISABLE TRIGGER eventhistory_no_delete')
    try:
        EventHistory.objects.filter(event__document_type__name__startswith='{PREFIX}').delete()
        Event.objects.filter(document_type__name__startswith='{PREFIX}').delete()
    finally:
        cursor.execute('ALTER TABLE core_eventhistory ENABLE ALWAYS TRIGGER eventhistory_no_delete')
for saved in SavedListFilter.objects.filter(owner__username='miriam', facility__name='Hauptstelle'):
    if saved_filter_name(saved).startswith('{PREFIX}'):
        saved.delete()
Case.objects.filter(title__startswith='{PREFIX}').delete()
Client.objects.filter(pseudonym__startswith='{PREFIX}').delete()
DocumentType.objects.filter(name__startswith='{PREFIX}').delete()
FieldTemplate.objects.filter(name__startswith='{PREFIX}').delete()
""",
    )


def test_contact_type_swap_chip_history_and_empty(staff_page, base_url, field_dataset):
    page, data = staff_page, field_dataset
    page.goto(base_url + "/events/")
    open_filter_panel(page)
    filter_by(
        page,
        lambda: page.locator("#event-doc_type").select_option(data["event_type"]),
        expected={"doc_type": [data["event_type"]]},
    )
    yes = page.locator(f"#f-{data['flag']}-yes")
    expect(yes).to_be_visible()
    filter_by(page, yes.check, expected={f"f.{data['flag']}": ["1"]})
    chip = page.get_by_role("link", name=f"Filter entfernen: {PREFIX} Aktiv: Ja", exact=True)
    expect(chip).to_be_visible()
    chip.click()
    expect(page.locator(f"#f-{data['flag']}-all")).to_be_checked()
    page.go_back(wait_until="domcontentloaded")
    expect(page.locator(f"#f-{data['flag']}-yes")).to_be_checked()
    open_filter_panel(page)
    lower = page.locator(f"#f-{data['number']}-lower")
    lower.fill("1000")
    filter_by(page, lambda: lower.press("Tab"), expected={f"f.{data['number']}.min": ["1000"]})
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
    open_filter_panel(page, "case")
    page.locator(f"#e-f-{data['flag']}-no").focus()
    filter_by(page, lambda: page.keyboard.press("Space"), entity="case", expected={f"e.f.{data['flag']}": ["0"]})
    expect(page.locator("#case-table")).to_contain_text(PREFIX + " Nein")
    expect(page.locator("#case-table")).not_to_contain_text(PREFIX + " Ja")


@pytest.mark.parametrize(
    "viewport",
    [{"width": 1280, "height": 900}, {"width": 768, "height": 900}, {"width": 390, "height": 844}],
    ids=["desktop", "tablet", "mobile"],
)
def test_contact_filters_work_without_javascript(browser, staff_page, base_url, field_dataset, viewport):
    data = field_dataset
    context = browser.new_context(
        java_script_enabled=False, storage_state=staff_page.context.storage_state(), viewport=viewport
    )
    try:
        page = context.new_page()
        page.goto(base_url + "/events/?" + urlencode({"doc_type": data["event_type"]}))
        open_filter_panel(page)
        page.locator("#event-mine").check()
        page.locator(f"#f-{data['flag']}-yes").check()
        page.locator("#event-submit").click()
        expect(page.locator("#event-mine")).to_be_checked()
        expect(page.locator(f"#f-{data['flag']}-yes")).to_be_checked()
        expect(page.get_by_role("link", name=f"Filter entfernen: {PREFIX} Aktiv: Ja", exact=True)).to_be_visible()
    finally:
        context.close()


def test_person_saved_filter_and_personal_columns(browser, staff_page, base_url, field_dataset):
    page, data = staff_page, field_dataset
    query = urlencode(
        {
            "doc_type": data["person_type"],
            f"f.{data['flag']}": "1",
            "e.doc_type": data["event_type"],
            f"e.f.{data['flag']}": "1",
        }
    )
    page.goto(base_url + "/clients/?" + query)
    expect(page.locator("#client-table")).to_contain_text(PREFIX + " Person")
    expect(page.locator("#client-table")).not_to_contain_text(PREFIX + " Ohne passenden Kontakt")
    page.get_by_role("link", name="Filter speichern", exact=True).click()
    page.get_by_label("Name").fill(PREFIX + " Gespeichert")
    page.get_by_role("button", name="Filter speichern", exact=True).click()
    page.wait_for_url("**/clients/?**saved=**")
    saved_url = page.url
    page.get_by_role("link", name=f"Filter entfernen: {PREFIX} Aktiv: Ja", exact=True).click()
    expect(page.locator("#saved-list-filters")).to_contain_text("geändert")
    expect(page.locator("#client-filters [name=saved]")).to_have_count(1)
    page.locator("#saved-list-filters > details > summary").click()
    page.locator("#saved-list-filters").get_by_role("link", name=PREFIX + " Gespeichert", exact=True).click()
    expect(page.locator(f"#f-{data['flag']}-yes")).to_be_checked()
    page.get_by_test_id("configure-list-columns").click()
    key = page.locator("#id_new_column option").filter(has_text=PREFIX + " Dauer").first.get_attribute("value")
    page.locator("#id_new_column").select_option(key)
    page.get_by_role("button", name="Hinzufügen", exact=True).click()
    page.get_by_role("button", name="Speichern", exact=True).click()
    try:
        expect(page.get_by_test_id("custom-list-columns")).to_contain_text("15")
        expect(page.get_by_test_id("column-row")).to_have_count(1)
        page.set_viewport_size({"width": 390, "height": 844})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    finally:
        context = browser.new_context(java_script_enabled=False, storage_state=page.context.storage_state())
        try:
            nojs = context.new_page()
            nojs.goto(saved_url)
            nojs.get_by_test_id("configure-list-columns").click()
            nojs.get_by_role("button", name="Standard wiederherstellen", exact=True).click()
            expect(nojs.get_by_test_id("custom-list-columns")).to_have_count(0)
        finally:
            context.close()


def test_field_switches_keep_read_search_filter_and_edit_independent(authenticated_page, base_url, field_dataset):
    page, data = authenticated_page, field_dataset
    edit = base_url + f"/config/field-templates/{data['switch_field']}/edit/"
    detail = base_url + f"/events/{data['switch_event']}/"
    filters = base_url + "/events/?doc_type=" + data["event_type"]

    def save_flags(**flags):
        page.goto(edit)
        for name, checked in flags.items():
            page.locator(f"[name={name}]").set_checked(checked)
        page.get_by_role("button", name="Speichern", exact=True).click()
        page.wait_for_url("**/config/field-templates/")

    page.goto(detail)
    expect(page.get_by_text("Markerfirma", exact=True)).to_be_visible()
    try:
        save_flags(show_in_read_views=False)
        page.goto(detail)
        expect(page.get_by_text("Markerfirma", exact=True)).to_have_count(0)
        page.goto(base_url + f"/events/{data['switch_event']}/edit/")
        expect(page.locator(f"[name={data['switch_slug']}]")).to_have_value("suchmarker")
        page.goto(base_url + "/search/?q=suchmarker")
        expect(page.locator("#search-results")).to_contain_text(PREFIX + " Kontakt")
        save_flags(is_searchable=False)
        page.goto(base_url + "/search/?q=suchmarker")
        expect(page.locator("#search-results")).to_contain_text("Keine Ergebnisse")
        page.goto(filters)
        expect(page.locator(f'[name="f.{data["switch_slug"]}"]')).to_have_count(2)
        save_flags(is_filterable=False)
        page.goto(filters)
        expect(page.locator(f'[name="f.{data["switch_slug"]}"]')).to_have_count(0)
    finally:
        save_flags(show_in_read_views=True, is_searchable=True, is_filterable=True)
    page.goto(detail)
    expect(page.get_by_text("Markerfirma", exact=True)).to_be_visible()
    page.goto(base_url + "/search/?q=suchmarker")
    expect(page.locator("#search-results")).to_contain_text(PREFIX + " Kontakt")
