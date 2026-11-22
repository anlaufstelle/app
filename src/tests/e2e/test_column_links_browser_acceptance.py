"""Browser acceptance for moving a record link to a custom column."""

import json
from urllib.parse import urlencode
from uuid import uuid4

import pytest
from django.urls import reverse
from playwright.sync_api import expect

from ._helpers import django_shell


@pytest.fixture
def column_records(e2e_env):
    marker = f"Abnahme {uuid4().hex[:8]}"
    lines = django_shell(
        e2e_env,
        f"""
import json
from core.models import Client, DocumentType, DocumentTypeField, Facility, FieldTemplate, PersonalListColumns, User
facility = Facility.objects.get(name='Hauptstelle')
user = User.objects.get(username='miriam')
preferences = PersonalListColumns.objects.filter(facility=facility, owner=user, list_kind='clients')
previous = preferences.values('columns', 'linked_columns', 'layout', 'revision').first()
doc_type = DocumentType.objects.create(facility=facility, entity_type='client', name='{marker}')
number = FieldTemplate.objects.create(facility=facility, name='{marker}', field_type='number')
DocumentTypeField.objects.create(document_type=doc_type, field_template=number)
filled = Client.objects.create(facility=facility, pseudonym='{marker} Null', created_by=user,
                               document_type=doc_type, data_json={{number.slug: 0}})
blank = Client.objects.create(facility=facility, pseudonym='{marker} Leer', created_by=user)
print('DATA ' + json.dumps({{'filled': str(filled.pk), 'blank': str(blank.pk), 'number': str(number.pk),
                           'type': str(doc_type.pk), 'previous': previous}}))
""",
    )
    data = json.loads(next(line[5:] for line in lines if line.startswith("DATA ")))
    yield marker, data
    django_shell(
        e2e_env,
        f"""
from core.models import Client, DocumentType, Facility, FieldTemplate, PersonalListColumns, User
Client.objects.filter(pk__in={[data["filled"], data["blank"]]!r}).delete()
DocumentType.objects.filter(pk='{data["type"]}').delete()
FieldTemplate.objects.filter(pk='{data["number"]}').delete()
scope = {{'facility': Facility.objects.get(name='Hauptstelle'), 'owner': User.objects.get(username='miriam'),
          'list_kind': 'clients'}}
previous = {data["previous"]!r}
if previous is None:
    PersonalListColumns.objects.filter(**scope).delete()
else:
    PersonalListColumns.objects.update_or_create(**scope, defaults=previous)
""",
    )


@pytest.mark.e2e
def test_column_links_with_keyboard_and_without_javascript(browser, base_url, _staff_storage_state, column_records):
    marker, data = column_records
    field_key = f"own:field:{data['number']}"
    params = urlencode({"q": marker, "no_default": "1"})
    url = base_url + reverse("core:client_list") + "?" + params
    for width, scripts in ((1440, True), (390, False)):
        page = browser.new_page(
            viewport={"width": width, "height": 920}, java_script_enabled=scripts, storage_state=_staff_storage_state
        )
        page.goto(url, wait_until="domcontentloaded")
        page.get_by_test_id("list-views-menu").click()
        page.get_by_test_id("configure-list-columns").click()
        expect(page.get_by_role("heading", name="Ansicht anpassen")).to_be_visible()
        page.get_by_role("button", name="Standard wiederherstellen").click()
        page.get_by_test_id("list-views-menu").click()
        page.get_by_test_id("configure-list-columns").click()
        page.locator(f'[data-catalogue-key="{field_key}"]').get_by_role("button").click()
        checkbox = page.locator(f'[data-column-key="{field_key}"]').get_by_role("checkbox")
        checkbox.focus()
        checkbox.press("Space")
        expect(checkbox).to_be_checked()
        page.locator('[data-column-key="own:base:id"]').get_by_role("checkbox").uncheck()
        page.get_by_role("button", name="Speichern", exact=True).click()
        record = page.locator(f'tr[data-pk="{data["filled"]}"]')
        zero = record.get_by_role("link", name=f"0 · {marker} Null")
        expect(zero).to_be_visible()
        unfilled = page.locator(f'tr[data-pk="{data["blank"]}"]')
        expect(unfilled.get_by_role("link", name=f"Öffnen · {marker} Leer")).to_be_visible()
        zero.focus()
        expect(zero).to_be_focused()
        zero.press("Enter")
        expect(page).to_have_url(base_url + reverse("core:client_detail", args=[data["filled"]]))
        page.close()
