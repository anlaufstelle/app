"""Create and reuse a case template without discarding form input."""

import re
from uuid import uuid4

import pytest
from playwright.sync_api import expect

from ._helpers import django_shell

pytestmark = pytest.mark.e2e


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
