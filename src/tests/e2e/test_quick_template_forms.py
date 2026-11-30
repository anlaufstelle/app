"""Create and reuse a case template without discarding form input."""

import re
from uuid import uuid4

import pytest
from playwright.sync_api import expect

from ._helpers import django_shell

pytestmark = pytest.mark.e2e


def test_template_type_switch_previews_valid_defaults(authenticated_page, base_url, e2e_env):
    suffix = uuid4().hex[:8]
    name = f"Vorlagenwechsel {suffix}"
    script = (
        "from core.models import DocumentType, Facility, QuickTemplate;"
        " facility = Facility.objects.get(name='Hauptstelle');"
        f" old = DocumentType.objects.create(facility=facility, name='Vorlagenart A {suffix}', entity_type='case');"
        f" new = DocumentType.objects.create(facility=facility, name='Vorlagenart B {suffix}', entity_type='case');"
        f" template = QuickTemplate.objects.create(facility=facility, document_type=old, name={name!r},"
        " prefilled_data={'__form__': {'title': 'Erstgespräch'}, 'alt': 'Auslaufender Wert'});"
        " print(template.pk, new.pk)"
    )
    template_id, type_id = django_shell(e2e_env, script)[-1].split()
    page = authenticated_page
    page.goto(f"{base_url}/config/quick-templates/", wait_until="domcontentloaded")
    row = page.get_by_role("row").filter(has_text=name)
    expect(row.get_by_test_id("quick-template-stale-prefill")).to_be_visible()
    row.get_by_test_id("quick-template-name").get_by_role("link", name=name, exact=True).click()
    page.get_by_role("link", name="Dokumentationstyp wechseln").click()
    page.locator('select[name="document_type"]').select_option(type_id)
    page.get_by_role("button", name="Weiter", exact=True).click()
    expect(page.locator('input[name="core-title"]')).to_have_value("Erstgespräch")
    expect(page.get_by_text("Beim Speichern entfallen Vorbelegungen", exact=False)).to_be_visible()
    page.get_by_role("button", name="Speichern", exact=True).click()
    expect(row.get_by_text(f"Vorlagenart B {suffix}")).to_be_visible()
    assert (
        django_shell(
            e2e_env,
            "from core.models import QuickTemplate;"
            f" print(QuickTemplate.objects.get(pk={template_id!r}).document_type_id)",
        )[-1]
        == type_id
    )


def test_case_template_prefills_new_forms_and_preserves_in_progress_input(
    authenticated_page, staff_page, base_url, e2e_env
):
    suffix = uuid4().hex[:8]
    type_id = next(
        line.removeprefix("TYPE|")
        for line in django_shell(
            e2e_env,
            f"""
from core.models import DocumentType, Facility
facility = Facility.objects.get(name="Hauptstelle")
doc_type = DocumentType.objects.create(facility=facility, name="Vorlagenfall {suffix}", entity_type="case")
print("TYPE|" + str(doc_type.pk))
""",
        )
        if line.startswith("TYPE|")
    )
    name = f"Erstgespräch {suffix}"
    admin = authenticated_page
    assert admin.goto(f"{base_url}/config/quick-templates/new/").status == 200
    admin.locator('select[name="document_type"]').select_option(type_id)
    admin.get_by_role("button", name="Weiter", exact=True).click()
    admin.locator('input[name="name"]').fill(name)
    admin.locator('input[name="core-title"]').fill("Erstes Gespräch")
    admin.get_by_role("button", name="Anlegen", exact=True).click()
    # Refs #2997: the ID is the row's only link, its name is "<short ID> · <entry>".
    expect(admin.get_by_role("link", name=re.compile(rf"^[0-9a-f]{{8}} · {re.escape(name)}$"))).to_be_visible()

    page = staff_page
    page.goto(f"{base_url}/cases/new/")
    template = page.get_by_role("link", name=name, exact=False)
    expect(template).not_to_have_attribute("target", "_blank")
    template.click()
    title = page.locator('input[name="title"]')
    expect(title).to_have_value("Erstes Gespräch")
    title.fill("Laufende Eingabe")

    with page.expect_popup() as selected:
        template.click()
    try:
        expect(selected.value.locator('input[name="title"]')).to_have_value("Erstes Gespräch")
        expect(title).to_have_value("Laufende Eingabe")
    finally:
        selected.value.close()
